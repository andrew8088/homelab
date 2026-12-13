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
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import tempfile
import time

PRIMARY = Path('/mnt/primary/k3s-storage')
STAGING = Path('/mnt/primary/.homelab-backup-staging')
VERIFY = Path('/mnt/primary/.homelab-backup-verification')
REPORTS = Path('/mnt/backup/homelab-backup-reports')
JOURNALS = Path('/var/lib/homelab-backup/recovery')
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
    temporary = path.with_name(path.name + '.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(data, stream, indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_json(path):
    return json.loads(Path(path).read_text())


def artifacts_support():
    spec = importlib.util.spec_from_file_location('artifacts_backup', Path(__file__).with_name('artifacts_backup.py'))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def reports_available():
    if not os.path.ismount('/mnt/backup'):
        return False
    observed = subprocess.run(['findmnt', '-rn', '-o', 'UUID', '--target', '/mnt/backup'],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return observed.returncode == 0 and observed.stdout.strip() == UUIDS['/mnt/backup']


def save_pause_state(run, records):
    # The OS-disk copy is authoritative, so a missing Backup drive cannot leave
    # applications permanently paused after a reboot or storage failure.
    write_json(JOURNALS / (run + '-paused.json'), records)
    if reports_available():
        write_json(REPORTS / (run + '-paused.json'), records)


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
    def save_paused():
        save_pause_state(RUN_ID, resumed)
    try:
        for dep in deployments:
            ns, name = dep['metadata']['namespace'], dep['metadata']['name']
            replicas = dep['spec'].get('replicas', 1)
            if replicas == 0 or (dep.get('status', {}).get('readyReplicas', 0) == 0 and ns != 'artifacts'):
                continue  # Preserve pre-existing unavailable workloads.
            fingerprint = deployment_fingerprint(dep)
            live = json.loads(command(K + ['get', '-n', ns, 'deployment/' + name, '-o', 'json']))
            if deployment_fingerprint(live) != fingerprint or live['spec'].get('replicas', 1) != replicas:
                raise RuntimeError('Deployment changed since capture inventory; refusing pause')
            for container in (dep['spec']['template']['spec'].get('initContainers', []) +
                              dep['spec']['template']['spec']['containers']):
                if '@sha256:' not in container['image']:
                    raise RuntimeError(f'Refusing to restart an unpinned image in {ns}/{name}; '
                                       'pin its running digest or use an online backup method first.')
            record = {'namespace': ns, 'deployment': name, 'replicas': replicas,
                      **fingerprint, 'paused_utc': datetime.datetime.now(datetime.timezone.utc).isoformat()}
            resumed.append(record)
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
        for record in list(reversed(resumed)):
            ns, name, replicas = record['namespace'], record['deployment'], record['replicas']
            try:
                live = json.loads(command(K + ['get', '-n', ns, 'deployment/' + name, '-o', 'json']))
                if deployment_fingerprint(live) != {key: record[key] for key in ['uid', 'template_sha256']}:
                    raise RuntimeError('Deployment identity/template changed; automatic replica restoration refused')
                if live['spec'].get('replicas', 1) not in [0, replicas]:
                    raise RuntimeError('Deployment replica intent changed; automatic restoration refused')
                command(K + ['scale', '-n', ns, 'deployment/' + name, f'--replicas={replicas}'])
                command(K + ['rollout', 'status', '-n', ns, 'deployment/' + name, '--timeout=300s'], timeout=330)
                log(f'Resumed and verified {ns}/{name}')
                resumed.remove(record)
                save_paused()
            except Exception as error:
                failures.append(str(error))
        if failures:
            raise RuntimeError('Workload recovery failed: ' + '; '.join(failures))


def deployment_fingerprint(dep):
    return {'uid': dep['metadata']['uid'],
            'template_sha256': hashlib.sha256(json.dumps(dep['spec']['template'], sort_keys=True).encode()).hexdigest()}


@contextlib.contextmanager
def artifacts_directory_lock(path, timeout=30):
    """Share the Go server's flock, including for unready/terminating writers."""
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or path.resolve() != path:
        raise RuntimeError('Unsafe Artifacts data directory')
    fd = os.open(path / '.artifacts.lock', os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RuntimeError('Unsafe Artifacts directory lock')
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('Timed out waiting for Artifacts writer lock; capture refused')
                time.sleep(0.25)
        yield
    finally:
        os.close(fd)


def process_identity(pid):
    try:
        start = (Path('/proc') / str(pid) / 'stat').read_text().rsplit(')', 1)[1].split()[19]
        return {'pid': int(pid), 'start_ticks': start,
                'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
    except FileNotFoundError:
        return None


def recover_paused(run):
    """Recover only the exact deployment/template paused by a dead capture."""
    if not re.fullmatch(r'\d{8}T\d{6}Z', run):
        raise RuntimeError('Invalid recovery run identifier')
    journal = JOURNALS / (run + '-paused.json')
    if not journal.exists():
        journal = REPORTS / (run + '-paused.json')
    if not journal.exists():
        return {'passed': True, 'recovered': [], 'active_capture': False}
    records = read_json(journal)
    if not records:
        save_pause_state(run, [])
        return {'passed': True, 'recovered': [], 'active_capture': False}
    owner_path = JOURNALS / (run + '-capture-owner.json')
    if not owner_path.exists():
        owner_path = REPORTS / (run + '-capture-owner.json')
    if not owner_path.exists():
        raise RuntimeError('Legacy pause journal has no owner proof; manual review required')
    owner = read_json(owner_path)
    if process_identity(owner['pid']) == owner:
        return {'passed': True, 'recovered': [], 'active_capture': True}
    recovered = []
    for record in list(records):
        if not all(key in record for key in ['uid', 'template_sha256']):
            raise RuntimeError('Legacy pause entry requires manual review')
        ns, name, replicas = record['namespace'], record['deployment'], record['replicas']
        live = json.loads(command(K + ['get', '-n', ns, 'deployment/' + name, '-o', 'json']))
        if deployment_fingerprint(live) != {key: record[key] for key in ['uid', 'template_sha256']}:
            raise RuntimeError('Paused deployment identity/template changed; human review required')
        if live['spec'].get('replicas', 1) not in [0, replicas]:
            raise RuntimeError('Paused deployment replica intent changed; human review required')
        command(K + ['scale', '-n', ns, 'deployment/' + name, f'--replicas={replicas}'])
        command(K + ['rollout', 'status', '-n', ns, 'deployment/' + name, '--timeout=300s'], timeout=330)
        records.remove(record)
        save_pause_state(run, records)
        recovered.append(ns + '/' + name)
    return {'passed': True, 'recovered': recovered, 'active_capture': False}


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
                shutil.copystat(original, target, follow_symlinks=False)
    elif source.is_symlink():
        destination.symlink_to(os.readlink(source))
        s = source.lstat()
        os.chown(destination, s.st_uid, s.st_gid, follow_symlinks=False)
        shutil.copystat(source, destination, follow_symlinks=False)
    else:
        shutil.copy2(source, destination)
        s = source.stat()
        os.chown(destination, s.st_uid, s.st_gid)
        shutil.copystat(source, destination)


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


def sqlite_copy_check(path):
    """SQLite may update/create WAL shared-memory files even for mode=ro.

    Keep the sealed recovery copy unchanged and validate a private disposable
    database plus its transaction sidecars instead.
    """
    with tempfile.TemporaryDirectory(prefix='sqlite-check-', dir=VERIFY) as temporary:
        target = Path(temporary) / path.name
        for suffix in ['', '-wal', '-journal']:
            source = path.with_name(path.name + suffix)
            if source.exists():
                if not source.is_file() or source.is_symlink():
                    raise RuntimeError('Unsafe SQLite verification input')
                shutil.copy2(source, target.with_name(target.name + suffix))
        return sqlite_check(target)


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
            extensions = pg_exec(namespace, deployment, 'psql', '-X', '-U', user, '-d', database, '-At',
                                 '-c', "SELECT extname || '|' || extversion FROM pg_extension ORDER BY extname;")
            records.append({'database': database, 'extensions': extensions,
                            'dump': str((target / (stem + '.dump')).relative_to(stage)),
                            'counts': str((target / (stem + '.counts')).relative_to(stage))})
    image = kget('deployment/' + deployment, namespace)['spec']['template']['spec']['containers'][0]['image']
    return {'namespace': namespace, 'deployment': deployment, 'user': user, 'image': image, 'databases': records,
            'roles': pg_exec(namespace, deployment, 'psql', '-X', '-U', user, '-d', 'postgres', '-At',
                            '-c', "SELECT rolname FROM pg_roles WHERE rolname !~ '^pg_' ORDER BY rolname;"),
            'shared_preload_libraries': pg_exec(namespace, deployment, 'psql', '-X', '-U', user,
                 '-d', 'postgres', '-At', '-c', 'SHOW shared_preload_libraries;').strip(),
            'version': pg_exec(namespace, deployment, 'psql', '-X', '-U', user, '-d', 'postgres', '-At',
                               '-c', 'SHOW server_version;').strip()}


def capture(stage):
    progress_path = stage / 'capture-progress.json'
    if stage.exists() and not progress_path.is_file():
        raise RuntimeError('Capture already exists; use a new run ID.')
    journals = {p.name: p for p in REPORTS.glob('*-paused.json')}
    journals.update({p.name: p for p in JOURNALS.glob('*-paused.json')})
    for journal in journals.values():
        if read_json(journal):
            raise RuntimeError('A previous run has workloads to recover; inspect its pause journal first.')
    owner = process_identity(os.getpid())
    if owner is None:
        raise RuntimeError('Cannot establish capture process identity')
    write_json(JOURNALS / (RUN_ID + '-capture-owner.json'), owner)
    if reports_available():
        write_json(REPORTS / (RUN_ID + '-capture-owner.json'), owner)
    resuming = progress_path.is_file()
    stage.mkdir(mode=0o700, exist_ok=resuming)
    report = read_json(progress_path) if resuming else {'created_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'postgres': [], 'sqlite': {}, 'paths': [], 'excluded': [], 'unavailable': []}
    report.setdefault('completed_namespaces', [])
    deployments = kget('deployments')['items']
    if any('persistentVolumeClaim' in v for d in deployments
           if d['metadata']['namespace'] not in ['kube-system', 'tailscale']
           for v in d['spec']['template']['spec'].get('volumes', [])):
        raise RuntimeError('A deployment uses a PVC; extend and review capture coverage before continuing')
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
    for source in ['/etc/rancher/k3s', '/etc/rancher/node', '/etc/fstab', '/etc/systemd/system/k3s.service',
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
        interruption_started = time.monotonic()
        with paused(clients):
            with contextlib.ExitStack() as locks:
                if namespace == 'artifacts':
                    if paths != {PRIMARY / 'artifacts-data'}:
                        raise RuntimeError('Artifacts hostPath coverage differs from its required data directory')
                    locks.enter_context(artifacts_directory_lock(PRIMARY / 'artifacts-data'))
                if namespace in DATABASES:
                    report['postgres'].append(capture_pg(stage, namespace))
                for path in sorted(paths):
                    if path in copied:
                        continue
                    copy_preserving(path, stage / 'files' / path.relative_to(PRIMARY))
                    copied.add(path)
                    report['paths'].append(str(path))
                    log('Captured ' + str(path))
        if namespace == 'artifacts':
            seconds = round(time.monotonic() - interruption_started, 2)
            report['artifacts_pause_seconds'] = seconds
            log('Artifacts interruption seconds=' + str(seconds) + (' WARNING: above 90-second warning budget' if seconds >= 90 else ''))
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
    if any(d['metadata']['namespace'] == 'artifacts' and d['metadata']['name'] == 'artifacts' for d in deployments):
        report['artifacts'] = artifacts_support().inspect_data(stage / 'files/artifacts-data', VERIFY)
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
            item = {'mode': stat.S_IMODE(s.st_mode), 'uid': s.st_uid, 'gid': s.st_gid,
                    'mtime_ns': s.st_mtime_ns,
                    'xattrs': {n: hashlib.sha256(os.getxattr(path, n, follow_symlinks=False)).hexdigest()
                               for n in sorted(os.listxattr(path, follow_symlinks=False))}}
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
    cache = Path('/var/cache/homelab-restic')
    cache.mkdir(mode=0o700, exist_ok=True)
    return command(['restic', '--cache-dir', str(cache), '--repo', f'/mnt/{destination}/homelab-restic', '--password-file',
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
    # Initial manual manifests predate extended attribute/mtime verification.
    if expected and 'mtime_ns' not in next(iter(expected.values())):
        observed = {p: {k: v for k, v in row.items() if k not in ['mtime_ns', 'xattrs']}
                    for p, row in observed.items()}
    if expected != observed:
        differences = sorted(set(expected) | set(observed))
        differences = [p for p in differences if expected.get(p) != observed.get(p)]
        raise RuntimeError(f'Restored file verification failed for {len(differences)} paths.')
    capture_report = read_json(restored / 'capture.json')
    for relative, counts in capture_report['sqlite'].items():
        if sqlite_copy_check(restored / relative) != counts:
            raise RuntimeError('Restored SQLite contents differ: ' + relative)
    artifacts_support().verify_snapshot(restored, VERIFY)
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
