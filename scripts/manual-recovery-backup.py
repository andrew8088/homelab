#!/usr/bin/env python3
"""Manual recovery capture, encrypted backup, and isolated restore verification.

Run as root on k3s-prod. No timers, retention, pruning, disk resizing, or
production restores are performed. Each invocation performs one explicit phase.
"""
import argparse
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import time

PRIMARY = Path('/mnt/primary/k3s-storage')
STAGING = Path('/mnt/primary/.homelab-backup-staging')
VERIFY = Path('/mnt/primary/.homelab-backup-verification')
REPORTS = Path('/mnt/backup/homelab-backup-reports')
KEYS = Path('/etc/homelab-backup')
RUN_ID = ''
UUIDS = {'/mnt/primary': 'd086f758-5c91-41d4-84a6-0aa7d89a411d',
         '/mnt/backup': '0a9b9252-ee36-4fd4-94f9-72c2de8e49e8',
         '/mnt/vault': 'c74c20bf-0406-4e09-9280-443c249aae6b'}
DATABASES = {'habits': ('postgres', 'postgres'), 'immich': ('postgres', 'immich'),
             'kept': ('kept-postgres', 'postgres')}
K = ['k3s', 'kubectl', '--context', 'default', '--request-timeout=30s']
COUNTS_SQL = """SELECT format('SELECT %L, count(*) FROM %I.%I;',
 schemaname || '.' || tablename, schemaname, tablename)
 FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')
 ORDER BY schemaname, tablename
\\gexec
"""


def log(message):
    print(datetime.datetime.now(datetime.timezone.utc).isoformat(), message, flush=True)


def command(args, output=None, timeout=600):
    if output:
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        with open(output, 'wb') as target:
            result = subprocess.run(args, stdout=target, stderr=subprocess.PIPE, timeout=timeout)
        text = ''
    else:
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        text = result.stdout.decode()
    if result.returncode:
        # Command output may contain secrets. Keep errors out of console logs.
        raise RuntimeError(f'{args[0]} failed with exit {result.returncode}; output withheld')
    return text


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + '\n')
    path.chmod(0o600)


def read_json(path):
    return json.loads(Path(path).read_text())


def preflight(vault=False):
    if os.geteuid() != 0:
        raise RuntimeError('Run this script as root.')
    for mount, uuid in UUIDS.items():
        if mount == '/mnt/vault' and not vault:
            continue
        if not os.path.ismount(mount):
            raise RuntimeError(f'Required filesystem is not mounted: {mount}')
        observed = command(['findmnt', '-rn', '-o', 'UUID', '--target', mount]).strip()
        if observed != uuid:
            raise RuntimeError(f'Filesystem identity mismatch: {mount}')
        if shutil.disk_usage(mount).free < 100 * 2**30:
            raise RuntimeError(f'Less than 100 GiB free: {mount}')
    for name in ['backup.password', 'vault.password']:
        s = (KEYS / name).stat()
        if s.st_uid != 0 or stat.S_IMODE(s.st_mode) != 0o600:
            raise RuntimeError(f'Unsafe key ownership/permissions: {name}')
    if not (KEYS / 'recovery.json').is_file():
        raise RuntimeError('1Password recovery reference is missing.')
    for path in [STAGING, VERIFY, REPORTS]:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.chmod(0o700)


def kget(resource, namespace=None):
    args = K + ['get', resource]
    args += ['-n', namespace] if namespace else ['-A']
    return json.loads(command(args + ['-o', 'json']))


def pg_exec(namespace, deployment, *args, output=None):
    return command(K + ['exec', '-n', namespace, 'deployment/' + deployment, '--', *args], output)


@contextlib.contextmanager
def pg_files(namespace, deployment, sources):
    dep = kget('deployment/' + deployment, namespace)
    selector = ','.join(f'{k}={v}' for k, v in dep['spec']['selector']['matchLabels'].items())
    pods = json.loads(command(K + ['get', 'pods', '-n', namespace, '-l', selector,
                                   '--field-selector=status.phase=Running', '-o', 'json']))['items']
    if len(pods) != 1:
        raise RuntimeError('Expected one PostgreSQL pod.')
    container = dep['spec']['template']['spec']['containers'][0]['name']
    status = next(c for c in pods[0]['status']['containerStatuses'] if c['name'] == container)
    cid = status['containerID'].split('://', 1)[1]
    pid = json.loads(command(['k3s', 'crictl', 'inspect', cid]))['info']['pid']
    temporary = pg_exec(namespace, deployment, 'mktemp', '-d', '/tmp/homelab-verify.XXXXXXXX').strip()
    if not temporary.startswith('/tmp/homelab-verify.'):
        raise RuntimeError('Unexpected temporary path.')
    host = Path(f'/proc/{pid}/root') / temporary.lstrip('/')
    uid = int(pg_exec(namespace, deployment, 'id', '-u').strip())
    gid = int(pg_exec(namespace, deployment, 'id', '-g').strip())
    try:
        for name, source in sources.items():
            destination = host / name
            if isinstance(source, Path):
                shutil.copyfile(source, destination)
            else:
                destination.write_text(source)
            os.chown(destination, uid, gid)
            destination.chmod(0o600)
        yield temporary
    finally:
        shutil.rmtree(host)


@contextlib.contextmanager
def paused(deployments):
    resumed = []
    journal = REPORTS / (RUN_ID + '-paused.json')
    def save_paused():
        write_json(journal, [{'namespace': ns, 'deployment': name, 'replicas': replicas}
                             for ns, name, replicas in resumed])
    try:
        for dep in deployments:
            ns, name = dep['metadata']['namespace'], dep['metadata']['name']
            replicas = dep['spec'].get('replicas', 1)
            if replicas == 0 or dep.get('status', {}).get('readyReplicas', 0) == 0:
                continue  # Preserve pre-existing unavailable workloads.
            for container in (dep['spec']['template']['spec'].get('initContainers', []) +
                              dep['spec']['template']['spec']['containers']):
                if container.get('imagePullPolicy') == 'Always' and '@sha256:' not in container['image']:
                    raise RuntimeError(f'Refusing to restart mutable Always-pull image in {ns}/{name}; '
                                       'pin its running digest or use an online backup method first.')
            resumed.append((ns, name, replicas))
            save_paused()
            log(f'Pausing {ns}/{name} for consistent capture')
            command(K + ['scale', '-n', ns, 'deployment/' + name, '--replicas=0'])
            selector = ','.join(f'{k}={v}' for k, v in dep['spec']['selector']['matchLabels'].items())
            deadline = time.monotonic() + 180
            while True:
                pods = json.loads(command(K + ['get', 'pods', '-n', ns, '-l', selector, '-o', 'json']))['items']
                if not any(p['status']['phase'] in ['Running', 'Pending'] for p in pods):
                    break
                if time.monotonic() > deadline:
                    raise RuntimeError(f'Timed out pausing {ns}/{name}')
                time.sleep(2)
        yield
    finally:
        failures = []
        for ns, name, replicas in list(reversed(resumed)):
            try:
                command(K + ['scale', '-n', ns, 'deployment/' + name, f'--replicas={replicas}'])
                command(K + ['rollout', 'status', '-n', ns, 'deployment/' + name, '--timeout=300s'], timeout=330)
                log(f'Resumed and verified {ns}/{name}')
                resumed.remove((ns, name, replicas))
                save_paused()
            except Exception as error:
                failures.append(str(error))
        if failures:
            raise RuntimeError('Workload recovery failed: ' + '; '.join(failures))


def copy_preserving(source, destination):
    source, destination = Path(source), Path(destination)
    if destination.exists():
        raise RuntimeError(f'Refusing to overwrite capture path: {destination}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir() and not source.is_symlink():
        shutil.copytree(source, destination, symlinks=True)
        for root, dirs, files in os.walk(source, followlinks=False):
            for name in ['.', *dirs, *files]:
                original = Path(root) / name
                target = destination / original.relative_to(source)
                s = original.lstat()
                os.chown(target, s.st_uid, s.st_gid, follow_symlinks=False)
    elif source.is_symlink():
        destination.symlink_to(os.readlink(source))
        s = source.lstat()
        os.chown(destination, s.st_uid, s.st_gid, follow_symlinks=False)
    else:
        shutil.copy2(source, destination)
        s = source.stat()
        os.chown(destination, s.st_uid, s.st_gid)


def sqlite_check(path):
    with path.open('rb') as f:
        if f.read(16) != b'SQLite format 3\x00':
            return None
    connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=30)
    try:
        try:
            check = connection.execute('PRAGMA integrity_check').fetchall()
        except sqlite3.OperationalError as error:
            if 'no such tokenizer: calibre' not in str(error):
                raise
            tool = Path('/var/tmp/homelab-calibre-verify/bin/calibre-debug')
            if not tool.is_file():
                raise RuntimeError('The isolated native Calibre verification tool is required.') from error
            code = (
                'import apsw,json; from calibre.constants import plugins; '
                f'c=apsw.Connection({str(path)!r},flags=apsw.SQLITE_OPEN_READONLY); '
                'plugins.load_apsw_extension(c,"sqlite_extension"); '
                'assert list(c.execute("PRAGMA integrity_check"))==[("ok",)]; '
                'tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type=\'table\' '
                'AND name NOT LIKE \'sqlite_%\' ORDER BY name")]; '
                'print(json.dumps({t:next(c.execute(\'SELECT count(*) FROM "\'+t.replace(\'"\',\'""\')+\'"\'))[0] for t in tables})); '
                'c.close()'
            )
            return json.loads(command([str(tool), '-c', code]))
        if check != [('ok',)]:
            raise RuntimeError(f'SQLite integrity check failed: {path.name}')
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {table: connection.execute('SELECT count(*) FROM "' + table.replace('"', '""') + '"').fetchone()[0]
                for table in tables}
    finally:
        connection.close()


def capture_pg(stage, namespace):
    deployment, user = DATABASES[namespace]
    target = stage / 'postgres' / namespace
    target.mkdir(parents=True)
    pg_exec(namespace, deployment, 'pg_dumpall', '-U', user, '--globals-only', output=target / 'roles.sql')
    databases = pg_exec(namespace, deployment, 'psql', '-X', '-U', user, '-d', 'postgres', '-At',
                        '-c', 'SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY datname;').splitlines()
    records = []
    with pg_files(namespace, deployment, {'counts.sql': COUNTS_SQL}) as temporary:
        for index, database in enumerate(databases):
            stem = f'database-{index}'
            pg_exec(namespace, deployment, 'pg_dump', '-U', user, '-d', database, '--format=custom', '--create',
                    output=target / (stem + '.dump'))
            pg_exec(namespace, deployment, 'psql', '-X', '-q', '-A', '-t', '-F', '|', '-v', 'ON_ERROR_STOP=1',
                    '-U', user, '-d', database, '-f', temporary + '/counts.sql', output=target / (stem + '.counts'))
            records.append({'database': database, 'dump': str((target / (stem + '.dump')).relative_to(stage)),
                            'counts': str((target / (stem + '.counts')).relative_to(stage))})
    return {'namespace': namespace, 'deployment': deployment, 'user': user, 'databases': records,
            'version': pg_exec(namespace, deployment, 'psql', '-X', '-U', user, '-d', 'postgres', '-At',
                               '-c', 'SHOW server_version;').strip()}


def capture(stage):
    progress_path = stage / 'capture-progress.json'
    if stage.exists() and not progress_path.is_file():
        raise RuntimeError('Capture already exists; use a new run ID.')
    for journal in REPORTS.glob('*-paused.json'):
        if read_json(journal):
            raise RuntimeError('A previous run has workloads to recover; inspect its pause journal first.')
    resuming = progress_path.is_file()
    stage.mkdir(mode=0o700, exist_ok=resuming)
    report = read_json(progress_path) if resuming else {'created_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'postgres': [], 'sqlite': {}, 'paths': [], 'excluded': [], 'unavailable': []}
    report.setdefault('completed_namespaces', [])
    deployments = kget('deployments')['items']
    if resuming:
        log('Resuming after completed namespaces: ' + ', '.join(report['completed_namespaces']))
        return finish_capture(stage, report, deployments)
    write_json(stage / 'cluster/deployments.json', {'items': deployments})
    for resources, name in [
        ('namespace,service,ingress,cronjob,job,configmap,secret,serviceaccount,role,rolebinding,pvc', 'namespaced'),
        ('clusterrole,clusterrolebinding,pv,storageclass,networkpolicy', 'cluster-scoped'),
        ('customresourcedefinition', 'crds'), ('nodes', 'nodes')]:
        command(K + ['get', resources, '-A', '-o', 'json'], output=stage / 'cluster' / (name + '.json'))
    server = Path('/var/lib/rancher/k3s/server')
    db = stage / 'cluster/k3s/server/db/state.db'
    db.parent.mkdir(parents=True)
    with sqlite3.connect((server / 'db/state.db').as_uri() + '?mode=ro', uri=True) as source:
        with sqlite3.connect(db) as destination:
            source.backup(destination)
    for relative in ['token', 'node-token', 'tls', 'cred', 'manifests']:
        source = server / relative
        if source.exists():
            copy_preserving(source, stage / 'cluster/k3s/server' / relative)
    for source in ['/etc/rancher/k3s', '/etc/fstab', '/etc/systemd/system/k3s.service',
                   '/etc/systemd/system/k3s.service.env', '/etc/netplan']:
        if Path(source).exists():
            copy_preserving(source, stage / 'host' / source.lstrip('/'))
    log('Captured cluster manifests, credentials, consistent SQLite datastore, and host configuration')
    command(K + ['exec', '-n', 'kept', 'deployment/kept', '--', 'kept', 'admin', 'backup', '--list'],
            output=stage / 'kept-native-backup-list.txt')
    command(K + ['exec', '-n', 'kept', 'deployment/kept', '--', 'kept', 'admin', 'backup', 'verify', '--read-data', '100%'],
            output=stage / 'kept-native-backup-check.txt')
    write_json(progress_path, report)
    return finish_capture(stage, report, deployments)


def finish_capture(stage, report, deployments):
    progress_path = stage / 'capture-progress.json'
    copied = {Path(path) for path in report['paths']}
    for namespace in sorted({d['metadata']['namespace'] for d in deployments} - {'kube-system', 'tailscale'}):
        if namespace in report['completed_namespaces']:
            continue
        deps = [d for d in deployments if d['metadata']['namespace'] == namespace]
        clients = [d for d in deps if (namespace not in DATABASES or d['metadata']['name'] != DATABASES[namespace][0])
                   and d['metadata']['name'] not in ['redis', 'samba']]
        paths = set()
        for dep in deps:
            for volume in dep['spec']['template']['spec'].get('volumes', []):
                if 'hostPath' not in volume:
                    continue
                path = Path(volume['hostPath']['path'])
                if path.is_relative_to(PRIMARY / 'files') or path.is_relative_to(PRIMARY / 'audiobooks') or 'ml-cache' in path.parts:
                    report['excluded'].append(str(path))
                elif namespace in DATABASES and dep['metadata']['name'] == DATABASES[namespace][0]:
                    report['excluded'].append(str(path) + ' (replaced by logical PostgreSQL exports)')
                elif path.is_relative_to(PRIMARY):
                    paths.add(path)
        if not paths and namespace not in DATABASES:
            continue
        report['unavailable'] += [d['metadata']['namespace'] + '/' + d['metadata']['name'] for d in clients
                                  if d.get('status', {}).get('readyReplicas', 0) == 0]
        with paused(clients):
            if namespace in DATABASES:
                report['postgres'].append(capture_pg(stage, namespace))
            for path in sorted(paths):
                if path in copied:
                    continue
                copy_preserving(path, stage / 'files' / path.relative_to(PRIMARY))
                copied.add(path)
                report['paths'].append(str(path))
                log('Captured ' + str(path))
        report['completed_namespaces'].append(namespace)
        write_json(progress_path, report)
    for path in sorted((PRIMARY / 'files').glob('*-export-*.tar.gz')):
        destination = stage / 'exports' / path.name
        if destination.exists():
            if hashlib.sha256(path.read_bytes()).digest() != hashlib.sha256(destination.read_bytes()).digest():
                raise RuntimeError('Existing export staging copy differs; refusing overwrite.')
        else:
            copy_preserving(path, destination)
        if str(path) not in report['paths']:
            report['paths'].append(str(path))
    log('Checking captured SQLite databases')
    for root, dirs, files in os.walk(stage):
        for name in files:
            path = Path(root) / name
            if path.is_symlink() or path.stat().st_size < 16:
                continue
            counts = sqlite_check(path)
            if counts is not None:
                report['sqlite'][str(path.relative_to(stage))] = counts
    report['excluded'] += ['Retired application directories not referenced by active deployments',
                           '/mnt/vault existing contents', 'Bulk Copyparty documents/media outside the explicit export files',
                           'Redis/Valkey transient state', 'Full Proxmox/VM bare-metal restore test']
    report['completed_utc'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    write_json(stage / 'capture.json', report)
    log(f'Capture complete: {len(report["postgres"])} PostgreSQL servers, {len(report["sqlite"])} SQLite files')


def file_manifest(stage):
    result = {}
    for root, dirs, files in os.walk(stage, followlinks=False):
        for name in dirs + files:
            path = Path(root) / name
            relative = str(path.relative_to(stage))
            if relative == 'file-manifest.json':
                continue
            s = path.lstat()
            item = {'mode': stat.S_IMODE(s.st_mode), 'uid': s.st_uid, 'gid': s.st_gid}
            if path.is_symlink():
                item['link'] = os.readlink(path)
            elif path.is_file():
                h = hashlib.sha256()
                with path.open('rb') as f:
                    for block in iter(lambda: f.read(8 * 2**20), b''):
                        h.update(block)
                item.update(size=s.st_size, sha256=h.hexdigest())
            else:
                item['directory'] = True
            result[relative] = item
    return result


def restic(destination, *args, output=None, timeout=7200):
    return command(['restic', '--repo', f'/mnt/{destination}/homelab-restic', '--password-file',
                    str(KEYS / (destination + '.password')), *args], output, timeout)


def ensure_repository(destination):
    repository = Path(f'/mnt/{destination}/homelab-restic')
    if (repository / 'config').exists():
        restic(destination, 'cat', 'config')
        return
    if repository.exists() and any(repository.iterdir()):
        raise RuntimeError('Refusing to initialize a nonempty directory.')
    if destination == 'vault':
        restic(destination, 'init', '--from-repo', '/mnt/backup/homelab-restic', '--from-password-file',
               str(KEYS / 'backup.password'), '--copy-chunker-params')
    else:
        restic(destination, 'init', '--repository-version', '2')
    repository.chmod(0o700)


def backup(stage, run):
    if not (stage / 'capture.json').is_file():
        raise RuntimeError('Complete capture is required.')
    for forbidden in ['files/files', 'files/audiobooks', 'files/immich/ml-cache']:
        if (stage / forbidden).exists():
            raise RuntimeError('Bulk/cache data is outside this recovery scope: ' + forbidden)
    write_json(stage / 'file-manifest.json', file_manifest(stage))
    ensure_repository('backup')
    log('Writing encrypted recovery snapshot to Backup')
    output = restic('backup', 'backup', '--json', '--host', 'k3s-prod', '--tag', 'manual-recovery',
                    '--tag', 'run=' + run, str(stage))
    summary = next(json.loads(line) for line in output.splitlines()
                   if json.loads(line).get('message_type') == 'summary')
    write_json(REPORTS / (run + '-backup.json'), summary)
    log('Backup snapshot created: ' + summary['snapshot_id'])


def verify(run, destination):
    summary = read_json(REPORTS / (run + '-backup.json'))
    snapshot = summary['snapshot_id']
    if destination == 'vault':
        snapshots = json.loads(restic('vault', 'snapshots', '--json', '--tag', 'run=' + run))
        if len(snapshots) != 1:
            raise RuntimeError('Expected one copied Vault snapshot for this run.')
        snapshot = snapshots[0]['id']
    log('Reading all encrypted repository data on ' + destination)
    restic(destination, 'check', '--read-data', output=REPORTS / (run + '-' + destination + '-check.log'))
    target = VERIFY / run / destination
    if target.exists():
        raise RuntimeError('Verification target already exists; refusing overwrite.')
    log('Restoring full snapshot from ' + destination)
    restic(destination, 'restore', snapshot, '--target', str(target), '--verify',
           output=REPORTS / (run + '-' + destination + '-restore.log'))
    restored = target / str(STAGING / run).lstrip('/')
    expected = read_json(restored / 'file-manifest.json')
    observed = file_manifest(restored)
    if expected != observed:
        differences = sorted(set(expected) | set(observed))
        differences = [p for p in differences if expected.get(p) != observed.get(p)]
        raise RuntimeError(f'Restored file verification failed for {len(differences)} paths.')
    capture_report = read_json(restored / 'capture.json')
    for relative, counts in capture_report['sqlite'].items():
        if sqlite_check(restored / relative) != counts:
            raise RuntimeError('Restored SQLite contents differ: ' + relative)
    pg_results = []
    for server in capture_report['postgres']:
        ns, deployment, user = server['namespace'], server['deployment'], server['user']
        for index, database in enumerate(server['databases']):
            dump = restored / database['dump']
            temporary_db = 'hbv_' + run.lower().replace('t', '').replace('z', '') + '_' + str(index)
            owned = False
            with pg_files(ns, deployment, {'database.dump': dump, 'counts.sql': COUNTS_SQL}) as temporary:
                try:
                    pg_exec(ns, deployment, 'pg_restore', '--list', temporary + '/database.dump')
                    pg_exec(ns, deployment, 'createdb', '-U', user, '--template=template0', temporary_db)
                    owned = True
                    pg_exec(ns, deployment, 'pg_restore', '-U', user, '--no-owner', '--exit-on-error',
                            '-d', temporary_db, temporary + '/database.dump')
                    counts = pg_exec(ns, deployment, 'psql', '-X', '-q', '-A', '-t', '-F', '|',
                                     '-v', 'ON_ERROR_STOP=1', '-U', user, '-d', temporary_db,
                                     '-f', temporary + '/counts.sql')
                    if counts != (restored / database['counts']).read_text():
                        raise RuntimeError('Restored PostgreSQL table counts differ.')
                    pg_results.append({'namespace': ns, 'database': database['database'],
                                       'tables': len(counts.splitlines()), 'passed': True})
                    log(f'Restore verified: {ns}/{database["database"]}')
                finally:
                    if owned:
                        pg_exec(ns, deployment, 'dropdb', '-U', user, '--if-exists', temporary_db)
    result = {'passed': True, 'snapshot_id': snapshot, 'destination': destination,
              'verified_files_and_directories': len(expected), 'sqlite_databases': len(capture_report['sqlite']),
              'postgres': pg_results, 'full_repository_read': True,
              'time_utc': datetime.datetime.now(datetime.timezone.utc).isoformat()}
    write_json(REPORTS / (run + '-' + destination + '-verified.json'), result)
    log(destination + ' verification PASSED')


def copy_vault(run):
    if not read_json(REPORTS / (run + '-backup-verified.json'))['passed']:
        raise RuntimeError('Backup must pass verification before copying to Vault.')
    ensure_repository('vault')
    snapshot = read_json(REPORTS / (run + '-backup.json'))['snapshot_id']
    log('Copying verified snapshot into independent Vault repository')
    restic('vault', 'copy', '--from-repo', '/mnt/backup/homelab-restic', '--from-password-file',
           str(KEYS / 'backup.password'), snapshot, output=REPORTS / (run + '-vault-copy.log'))


def main():
    global RUN_ID
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['capture', 'backup', 'verify-backup', 'copy-vault', 'verify-vault'])
    parser.add_argument('--run', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'\d{8}T\d{6}Z', args.run):
        parser.error('Run ID must use YYYYMMDDTHHMMSSZ format.')
    RUN_ID = args.run
    os.umask(0o077)
    preflight(vault=args.phase in ['copy-vault', 'verify-vault'])
    lock = open('/run/lock/homelab-manual-backup.lock', 'a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    def interrupted(signum, frame):
        raise SystemExit(f'Interrupted by signal {signum}; restoring paused workloads')
    for signum in [signal.SIGTERM, signal.SIGHUP]:
        signal.signal(signum, interrupted)
    stage = STAGING / args.run
    if args.phase == 'capture':
        capture(stage)
    elif args.phase == 'backup':
        backup(stage, args.run)
    elif args.phase.startswith('verify-'):
        verify(args.run, args.phase.split('-')[1])
    else:
        copy_vault(args.run)


if __name__ == '__main__':
    main()
