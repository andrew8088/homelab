#!/usr/bin/env python3
"""Start one offline rehearsal group at a time and record readiness and local HTTP."""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid


GROUPS = {
    'habits': ('habits', ['postgres', 'metabase'], [('metabase', 3000, '/api/health')]),
    'kept': ('kept', ['kept-postgres', 'kept'], [('kept', 8080, '/readyz')]),
    'immich': ('immich', ['postgres', 'redis', 'immich'], [('immich', 2283, '/api/server/ping')]),
    'lira': ('lira', ['lira'], [('lira', 3000, '/')]),
    'audiobookshelf': ('audiobookshelf', ['audiobookshelf'], [('audiobookshelf', 80, '/')]),
    'bible': ('bible', ['bible'], [('bible', 3000, '/readyz')]),
    'calibre-web': ('calibre-web', ['calibre-web'], [('calibre-web', 8083, '/')]),
    'copyparty': ('copyparty', ['copyparty', 'samba'], [('copyparty', 3923, '/')]),
    'freshrss': ('freshrss', ['freshrss'], [('freshrss', 80, '/')]),
    'homeassistant': ('homeassistant', ['homeassistant'], [('homeassistant', 8123, '/')]),
    'jellyfin': ('jellyfin', ['jellyfin'], [('jellyfin', 8096, '/System/Info/Public')]),
    'matterjs-server': ('matterjs-server', ['matterjs-server'], [('matterjs-server', 5580, '/')]),
    'questionable': ('questionable', ['questionable'], [('questionable', 3000, '/readyz')]),
    'artifacts': ('artifacts', ['artifacts'], [('artifacts', 8080, '/readyz')]),
}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('guest_uuid', type=uuid.UUID)
    cli.add_argument('group', choices=GROUPS)
    args = cli.parse_args()
    if uuid.UUID(Path('/sys/class/dmi/id/product_uuid').read_text().strip()) != args.guest_uuid:
        raise RuntimeError('Rehearsal guest identity mismatch')
    if any((nic / 'device').exists() for nic in Path('/sys/class/net').iterdir()):
        raise RuntimeError('Unexpected hardware network interface')
    if subprocess.check_output(['ip', 'route', 'show', 'default']):
        raise RuntimeError('Unexpected default route')
    ns, names, probes = GROUPS[args.group]
    k = ['/opt/homelab-rehearsal/k3s', 'kubectl', '--kubeconfig', '/run/homelab-rehearsal-kubeconfig',
         '--context', 'default', '-n', ns]
    root = Path('/var/lib/homelab-rehearsal')
    receipt = root / (ns + '-postgres-passed.json')
    if ns in ['habits', 'kept', 'immich']:
        if not receipt.is_file() or json.loads(receipt.read_bytes()).get('passed') is not True:
            raise RuntimeError('Run and verify the database restore before releasing clients')
    if ns == 'lira':
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location('recovery', Path(__file__).with_name('manual-recovery-backup.py'))
        recovery = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recovery)
        recovery.VERIFY = root / 'sqlite-work'
        recovery.VERIFY.mkdir(mode=0o700, exist_ok=True)
        inventory = json.loads((root / 'media/capture.json').read_bytes())['sqlite']
        databases = {name: counts for name, counts in inventory.items() if name.startswith('files/lira-data/')}
        if not databases:
            raise RuntimeError('No Lira SQLite databases in the captured inventory')
        for name, counts in databases.items():
            target = Path('/mnt/primary/k3s-storage') / Path(name).relative_to('files')
            if recovery.sqlite_copy_check(target) != counts:
                raise RuntimeError('Lira SQLite integrity or counts differ')
        print(f'{len(databases)} restored Lira SQLite databases matched the recovery inventory')
    started = []

    if ns == 'artifacts':
        sys.dont_write_bytecode = True
        import artifacts_backup
        observed = artifacts_backup.inspect_data(Path('/mnt/primary/k3s-storage/artifacts-data'), root / 'artifacts-sqlite-work')
        captured = json.loads((root / 'media/capture.json').read_bytes()).get('artifacts')
        if observed != captured:
            raise RuntimeError('Artifacts revision inventory differs before rehearsal startup')
        deployment = json.loads(subprocess.check_output([*k, 'get', 'deployment', 'artifacts', '-o', 'json']))
        ports = {p['containerPort'] for c in deployment['spec']['template']['spec']['containers'] for p in c.get('ports', [])}
        if 8081 in ports:
            probes = [*probes, ('artifacts', 8081, '/readyz')]
        print('Artifacts SQLite, foreign keys, digests and revision receipts verified before startup')

    def quiet(*command):
        subprocess.run(command, stdout=subprocess.DEVNULL, check=True)

    if ns == 'matterjs-server':
        quiet(*k, 'set', 'env', 'deployment/matterjs-server', 'PRIMARY_INTERFACE=rehearsal0')
    try:
        for name in names:
            deployment = 'deployment/' + name
            started.append(name)
            quiet(*k, 'scale', deployment, '--replicas=1')
            quiet(*k, 'rollout', 'status', deployment, '--timeout=7m')
        for name, port, path in probes:
            dep = json.loads(subprocess.check_output([*k, 'get', 'deployment', name, '-o', 'json']))
            selector = ','.join(f'{key}={value}' for key, value in dep['spec']['selector']['matchLabels'].items())
            pods = json.loads(subprocess.check_output([*k, 'get', 'pods', '-l', selector, '-o', 'json']))['items']
            ready = [p['status']['podIP'] for p in pods if not p['metadata'].get('deletionTimestamp')
                     and any(c['type'] == 'Ready' and c['status'] == 'True' for c in p['status'].get('conditions', []))]
            ip, = ready
            if ns == 'matterjs-server':
                ip = '127.0.0.1'
            deadline = time.monotonic() + 180
            while True:
                response = subprocess.run(['curl', '--silent', '--max-time', '5', '--output', '/dev/null',
                                           '--write-out', '%{http_code}', f'http://{ip}:{port}{path}'],
                                          capture_output=True, text=True)
                status = response.stdout
                if response.returncode == 0 and status.startswith(('2', '3')):
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError(f'{ns}/{name} HTTP did not become ready (last status {status})')
                time.sleep(3)
            print(f'{ns}/{name} HTTP {status}')
        print(json.dumps({'namespace': ns, 'deployments_ready': len(names), 'http_checks': len(probes), 'passed': True}))
    finally:
        for name in reversed(started):
            quiet(*k, 'scale', 'deployment/' + name, '--replicas=0')
        quiet(*k, 'wait', '--for=delete', 'pods', '--all', '--timeout=3m')


if __name__ == '__main__':
    main()
