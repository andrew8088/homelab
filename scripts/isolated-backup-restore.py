#!/usr/bin/env python3
"""Restore databases and start Lira in disposable no-network containers.

Only decrypted verification copies are mounted. No Kubernetes deployment is
created, and no production file or PostgreSQL service is used by the tests.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import secrets
import subprocess
import time
import uuid

import backup_fs as fs
from backup_image_archive import image_reference

CTR = ['k3s', 'ctr']


def command(args, timeout=1800):
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    fs.require(result.returncode == 0, f'Isolated {Path(args[0]).name} command failed; private output withheld')
    return result.stdout.decode()


@contextlib.contextmanager
def container(image, work, mounts, env=(), user=None, args=(), memory=1536 * 2**20):
    image = image_reference(image)
    name = 'homelab-restore-' + uuid.uuid4().hex
    pidfile = work / (name + '.pid')
    options = ['--pid-file', str(pidfile), '--memory-limit', str(memory),
               '--cpus', '1', '--label', 'homelab.backup-test=true']
    for source, destination, readonly in mounts:
        fs.require(source.resolve() == source and not source.is_symlink(), 'Unsafe isolated test mount')
        options += ['--mount', f'type=bind,src={source},dst={destination},options=rbind' + (':ro' if readonly else ':rw')]
    for item in env:
        options += ['--env', item]
    if user:
        options += ['--user', user]
    log = work / (name + '.log')
    with log.open('xb') as output:
        child = subprocess.Popen(CTR + ['run', *options, image, name, *args], stdout=output, stderr=output)
        try:
            deadline = time.monotonic() + 60
            while not pidfile.exists():
                fs.require(child.poll() is None and time.monotonic() < deadline, 'Isolated container failed to start')
                time.sleep(1)
            pid = int(pidfile.read_text())
            fs.require(os.readlink(f'/proc/{pid}/ns/net') != os.readlink('/proc/1/ns/net'),
                       'Restore container unexpectedly shares host networking')
            # No --cni or --net-host: only the container loopback interface exists.
            interfaces = json.loads(command(['nsenter', '-t', str(pid), '-n', 'ip', '-j', 'link', 'show']))
            fs.require([i['ifname'] for i in interfaces] == ['lo'], 'Unexpected restore-container network interface')
            command(['nsenter', '-t', str(pid), '-n', 'ip', 'link', 'set', 'dev', 'lo', 'up'])
            def inside(*args):
                fs.require(child.poll() is None, 'Isolated container exited unexpectedly')
                return command(CTR + ['tasks', 'exec', '--exec-id', uuid.uuid4().hex, name, *args])
            yield inside
        finally:
            # This ID was generated here and belongs only to this test.
            subprocess.run(CTR + ['tasks', 'kill', '--signal', 'SIGKILL', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                child.wait(timeout=30)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            subprocess.run(CTR + ['tasks', 'delete', '--force', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(CTR + ['containers', 'delete', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_for(operation, timeout=120):
    deadline = time.monotonic() + timeout
    while True:
        try:
            return operation()
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)


def postgres(restored, work, server, counts_sql):
    ns = server['namespace']
    fs.require(re.fullmatch('[a-z0-9-]+', ns) is not None, 'Unsafe PostgreSQL namespace')
    target = work / ns
    target.mkdir(mode=0o700)
    inputs = work / (ns + '-input')
    shutil.copytree(restored / 'postgres' / ns, inputs)
    inputs.chmod(0o755)
    for path in inputs.iterdir():
        fs.require(path.is_file() and not path.is_symlink(), 'Unexpected PostgreSQL input')
        path.chmod(0o444)
    image = image_reference(server['image'])
    # Learn the image's native account without relying on host account mappings.
    user = command(CTR + ['run', '--rm', image, 'hb-id-' + uuid.uuid4().hex,
                          'sh', '-c', 'printf "%s:%s" "$(id -u postgres)" "$(id -g postgres)"']).strip()
    fs.require(re.fullmatch(r'\d+:\d+', user) is not None, 'Invalid PostgreSQL image account')
    uid, gid = map(int, user.split(':'))
    os.chown(target, uid, gid)
    (target / 'counts.sql').write_text(counts_sql)
    (target / 'counts.sql').chmod(0o644)
    admin = 'hb_restore_' + uuid.uuid4().hex
    preload = server['shared_preload_libraries']
    # PostgreSQL command setting is passed as one shell-quoted pg_ctl argument.
    options = '-c listen_addresses= -c unix_socket_directories=/test -c shared_preload_libraries=' + shlex.quote(preload)
    script = ('set -eu; initdb -D /test/db -U ' + admin + ' --auth=trust > /test/init.log; '
              'pg_ctl -D /test/db -l /test/postgres.log -o ' + shlex.quote(options) + ' start; '
              'exec sleep infinity')
    with container(image, work, [(target, '/test', False), (inputs, '/recovery', True)],
                   user=user, args=['sh', '-c', script]) as inside:
        def sql(database, *args):
            return inside('psql', '-h', '/test', '-X', '-v', 'ON_ERROR_STOP=1', '-U', admin, '-d', database, *args)
        wait_for(lambda: inside('pg_isready', '-h', '/test', '-U', admin))
        sql('template1', '-f', '/recovery/roles.sql')
        roles = sql('template1', '-At', '-c', "SELECT rolname FROM pg_roles WHERE rolname !~ '^pg_' AND rolname <> '" + admin + "' ORDER BY rolname;")
        fs.require(roles == server['roles'], 'Restored roles differ')
        results = []
        for database in server['databases']:
            fs.relative(database['dump'])
            fs.require(Path(database['dump']).parent == Path('postgres') / ns, 'Unexpected PostgreSQL dump scope')
            inside('pg_restore', '-h', '/test', '-U', admin, '--clean', '--if-exists', '--create',
                   '--exit-on-error', '-d', 'template1', '/recovery/' + Path(database['dump']).name)
            counts = sql(database['database'], '-q', '-A', '-t', '-F', '|', '-f', '/test/counts.sql')
            fs.require(counts == (restored / database['counts']).read_text(), 'Restored PostgreSQL table counts differ')
            extensions = sql(database['database'], '-At', '-c', "SELECT extname || '|' || extversion FROM pg_extension ORDER BY extname;")
            fs.require(extensions == database['extensions'], 'Restored PostgreSQL extensions differ')
            results.append({'namespace': ns, 'database': database['database'], 'passed': True,
                            'tables': len(counts.splitlines()), 'roles_and_extensions': True})
        return results


def lira(restored, work, recovery):
    deployments = json.loads((restored / 'cluster/deployments.json').read_text())['items']
    deployment = next(d for d in deployments if d['metadata']['namespace'] == 'lira' and d['metadata']['name'] == 'lira')
    image = deployment['spec']['template']['spec']['containers'][0]['image']
    target = work / 'lira-data'
    recovery.copy_preserving(restored / 'files/lira-data', target)
    secret = work / 'lira-secret'
    secret.write_text(uuid.uuid4().hex)
    secret.chmod(0o444)
    with container(image, work, [(target, '/data', False), (secret, '/test-token', True)],
                   env=['LIRA_DB_DIR=/data', 'LIRA_SPENDING_REVIEW_TOKEN_FILE=/test-token']) as inside:
        # Request originates inside its own network namespace; no published port.
        wait_for(lambda: inside('node', '-e',
            'fetch("http://127.0.0.1:3000/").then(r=>{if(r.status!==200)process.exit(1)}).catch(()=>process.exit(1))'))
    count = 0
    for path in target.rglob('*'):
        if path.is_file() and not path.is_symlink() and path.stat().st_size >= 16:
            if recovery.sqlite_check(path) is not None:
                count += 1
    fs.require(count > 0, 'Lira test did not find restored SQLite data')
    return {'passed': True, 'http_status': 200, 'sqlite_databases': count, 'network': 'isolated'}


def artifacts(restored, work, recovery):
    """Use the captured image on a second disposable copy with synthetic auth."""
    import artifacts_backup
    deployment = artifacts_backup.deployment(restored)
    if deployment is None:
        return None  # Older recovery points predate the application.
    image, = [c['image'] for c in deployment['spec']['template']['spec']['containers'] if c['name'] == 'artifacts']
    artifacts_backup.verify_source(restored, image)
    target = work / 'artifacts-data'
    recovery.copy_preserving(restored / 'files/artifacts-data', target)
    token = secrets.token_urlsafe(32)
    config = work / 'artifacts-test-config.json'
    configuration = {'viewer_origin': 'https://restore.invalid', 'owner_login': 'restore@example.invalid',
        'owner_id': 'owner', 'trusted_proxy_cidrs': ['127.0.0.1/32'],
        'tokens': [{'id': 'isolated-restore', 'sha256': hashlib.sha256(token.encode()).hexdigest(),
                    'scopes': ['read', 'create', 'append', 'upload']}]}
    credential = work / 'artifacts-test-token'
    credential.write_text(token)
    credential.chmod(0o400)
    os.chown(credential, 10001, 10001)
    receipts = work / 'artifacts-test-receipts.json'
    receipts.touch(mode=0o600)
    os.chown(receipts, 10001, 10001)
    verified = json.loads(command(CTR + ['run', '--rm', '--user', '10001:10001', '--mount',
        f'type=bind,src={target},dst=/data,options=rbind:rw', image_reference(image), 'hb-artifacts-verify-' + uuid.uuid4().hex,
        '/artifacts', 'verify', '--data', '/data']))
    fs.require(verified['schema'] in artifacts_backup.SUPPORTED_SCHEMAS, 'Unexpected Artifacts restore schema')
    if verified['schema'] >= 3:
        configuration.update(renderer_origin='https://restore-run.invalid', renderer_proxy_cidrs=['127.0.0.1/32'])
    config.write_text(json.dumps(configuration))
    config.chmod(0o444)
    scratch = work / 'artifacts-scratch'
    scratch.mkdir(mode=0o700)
    os.chown(scratch, 10001, 10001)
    mounts = [(target, '/data', False), (config, '/test-config', True),
              (credential, '/test-token', True), (receipts, '/test-receipts', False), (scratch, '/tmp', False)]
    args = ['/artifacts', 'serve', '--data', '/data', '--config', '/test-config', '--listen', '127.0.0.1:8080']
    smoke = ['/artifacts', 'smoke', '--token-file', '/test-token', '--receipts', '/test-receipts']
    if verified['schema'] >= 3:
        args += ['--render-listen', '127.0.0.1:8081']
        smoke += ['--renderer-endpoint', 'http://127.0.0.1:8081']
    inventory = json.loads((restored / 'capture.json').read_text())['artifacts']
    fixture = artifacts_backup.fixture_descriptor(restored, inventory)
    if fixture is not None:
        fs.require(verified['schema'] >= 3, 'Synthetic saved-data fixture requires schema 3')
        fixture_path = work / 'artifacts-test-fixture.json'
        fixture_path.write_text(json.dumps(fixture))
        fixture_path.chmod(0o444)
        mounts.append((fixture_path, '/test-fixture', True))
        smoke += ['--fixture', '/test-fixture']
    started = time.monotonic()
    try:
        with container(image, work, mounts, user='10001:10001', args=args, env=['GOMEMLIMIT=384MiB'], memory=512 * 2**20) as inside:
            result = json.loads(wait_for(lambda: inside(*smoke)))
            fs.require(result.get('passed') is True, 'Artifacts HTTP/MCP restore smoke failed')
        # The helper intentionally SIGKILLs this disposable process. Reopen the
        # same copy and require durable receipts/old links to survive the crash.
        with container(image, work, mounts, user='10001:10001', args=args, env=['GOMEMLIMIT=384MiB'], memory=512 * 2**20) as inside:
            result = json.loads(wait_for(lambda: inside(*smoke, '--replay')))
            fs.require(result.get('passed') is True, 'Artifacts restart/replay failed')
            fs.require(fixture is None or result.get('fixture_checked') is True, 'Captured synthetic saved data was not tested')
        return {'passed': True, 'schema': verified['schema'], 'original_versions': verified['versions'],
                'protocols': result['protocols'], 'restart_and_retry': True, 'original_media': verified.get('media', 0),
                'original_state_keys': verified.get('state_keys', 0), 'original_checkpoints': verified.get('checkpoints', 0),
                'synthetic_fixture': fixture is not None, 'saved_data': result.get('saved_data', False),
                'network': 'isolated loopback only', 'seconds': round(time.monotonic() - started, 2)}
    finally:
        credential.unlink(missing_ok=True)


def verify(restored, work, recovery):
    fs.require(not work.exists() and restored.resolve() == restored, 'Unsafe/reused isolated restore target')
    expected = json.loads((restored / 'file-manifest.json').read_text())
    fs.require(expected == recovery.file_manifest(restored), 'Verified recovery files changed before rehearsal')
    work.mkdir(mode=0o700)
    report = json.loads((restored / 'capture.json').read_text())
    results = []
    for server in report['postgres']:
        results += postgres(restored, work, server, recovery.COUNTS_SQL)
    return {'passed': True, 'postgres': results, 'lira': lira(restored, work, recovery),
            'artifacts': artifacts(restored, work, recovery),
            'production_volumes_mounted': False, 'host_network_used': False}
