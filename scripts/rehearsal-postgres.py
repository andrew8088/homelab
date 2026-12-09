#!/usr/bin/env python3
"""Restore one application database server in the physically disconnected rehearsal guest."""
import argparse
import json
from pathlib import Path
import subprocess
import uuid

from importlib.util import module_from_spec, spec_from_file_location


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('guest_uuid', type=uuid.UUID)
    parser.add_argument('stage', type=Path)
    parser.add_argument('namespace', choices=['habits', 'kept', 'immich'])
    args = parser.parse_args()
    if args.guest_uuid != uuid.UUID(Path('/sys/class/dmi/id/product_uuid').read_text().strip()):
        raise RuntimeError('Rehearsal guest identity mismatch')
    if any((p / 'device').exists() for p in Path('/sys/class/net').iterdir()):
        raise RuntimeError('Guest has a hardware network interface')
    k = ['/opt/homelab-rehearsal/k3s', 'kubectl', '--kubeconfig', '/run/homelab-rehearsal-kubeconfig',
         '--context', 'default', '-n', args.namespace]
    report = json.loads((args.stage / 'capture.json').read_bytes())
    server, = [r for r in report['postgres'] if r['namespace'] == args.namespace]
    dep = server['deployment']
    user = server['user']
    deps = json.loads(subprocess.check_output(k + ['get', 'deployments', '-o', 'json']))['items']
    if any(d['spec']['replicas'] for d in deps if d['metadata']['name'] != dep):
        raise RuntimeError('Application clients must remain stopped during SQL restore')
    backup = args.stage / 'postgres' / args.namespace
    command = k + ['exec', '-i', 'deployment/' + dep, '--']

    def inside(args, data=None):
        return subprocess.check_output(command + args, input=data)

    def query(database, statement):
        return inside(['psql', '-X', '-qAt', '-F', '|', '-v', 'ON_ERROR_STOP=1',
                       '-U', user, '-d', database, '-f', '-'], statement.encode()).decode()

    # The disposable server's entrypoint creates its login during initdb.
    # Keep the captured ALTER ROLE clauses, including its password verifier.
    existing = set(query('template1', "SELECT 'CREATE ROLE ' || quote_ident(rolname) || ';' FROM pg_roles;").splitlines())
    roles = (backup / 'roles.sql').read_text().splitlines(keepends=True)
    query('template1', ''.join(line for line in roles if line.rstrip('\n') not in existing))
    if query('template1', 'SHOW server_version;').strip() != server['version']:
        raise RuntimeError('PostgreSQL version differs from the captured server')
    if query('template1', 'SHOW shared_preload_libraries;').strip() != server['shared_preload_libraries']:
        raise RuntimeError('PostgreSQL preload libraries differ from the captured server')
    actual = query('template1', "SELECT rolname FROM pg_roles WHERE rolname !~ '^pg_' ORDER BY rolname;")
    if actual != server['roles']:
        raise RuntimeError('Recovered roles differ')
    spec = spec_from_file_location('capture', args.stage / 'extras/backup-tooling/manual-recovery-backup.py')
    capture = module_from_spec(spec)
    spec.loader.exec_module(capture)
    for db in server['databases']:
        dump = args.stage / db['dump']
        if dump.resolve().parent != backup.resolve():
            raise RuntimeError('Unexpected database archive location')
        with dump.open('rb') as stream:
            subprocess.run(command + ['pg_restore', '-U', user, '--clean', '--if-exists', '--create',
                           '--exit-on-error', '-d', 'template1'], stdin=stream, check=True)
        counts = query(db['database'], capture.COUNTS_SQL)
        extensions = query(db['database'], "SELECT extname || '|' || extversion FROM pg_extension ORDER BY extname;")
        if counts != (args.stage / db['counts']).read_text() or extensions != db['extensions']:
            raise RuntimeError('Recovered database counts or extensions differ')
    print(json.dumps({'namespace': args.namespace, 'databases_verified': len(server['databases']), 'passed': True}))


if __name__ == '__main__':
    main()
