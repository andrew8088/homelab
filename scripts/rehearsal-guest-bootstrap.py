#!/usr/bin/env python3
"""Start only the restored API server in an isolated, disposable Proxmox guest."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('guest_uuid', type=uuid.UUID)
    parser.add_argument('stage', type=Path)
    parser.add_argument('manifest_sha256')
    args = parser.parse_args()
    identity = uuid.UUID(Path('/sys/class/dmi/id/product_uuid').read_text().strip())
    require(identity == args.guest_uuid, 'Guest identity differs from the owned rehearsal VM')
    require(list(Path('/sys/class/net').iterdir()) == [Path('/sys/class/net/lo')], 'Guest must have only loopback')
    stage = args.stage.resolve(strict=True)
    manifest = stage / 'file-manifest.json'
    require(hashlib.sha256(manifest.read_bytes()).hexdigest() == args.manifest_sha256,
            'Media manifest differs from the authenticated snapshot')
    # Verify the supplied verifier before importing any code from the medium.
    rows = json.loads(manifest.read_bytes())
    verifier = 'extras/backup-tooling/manual-recovery-backup.py'
    require(hashlib.sha256((stage / verifier).read_bytes()).hexdigest() == rows[verifier]['sha256'],
            'Recovery verifier differs from the authenticated manifest')
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('recovery', stage / verifier)
    recovery = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recovery)
    require(recovery.file_manifest(stage) == rows, 'Rehearsal media content or metadata differs')
    server = stage / 'cluster/k3s/server'
    captured = json.loads((stage / 'cluster/nodes.json').read_text())['items']
    require(len(captured) == 1, 'Expected a single captured node')
    node = captured[0]['metadata']['name']
    address, = [a['address'] for a in captured[0]['status']['addresses'] if a['type'] == 'InternalIP']
    require(node == 'k3s-prod' and address == '192.168.0.30', 'Unexpected recovery node identity')
    data = Path('/var/lib/rancher/k3s')
    require(not data.exists(), 'Refusing to replace an existing rehearsal datastore')
    require(not Path('/etc/rancher/node/password').exists(), 'Template already has a K3s node identity')
    run('systemctl', 'mask', '--now', 'k3s.service', 'k3s-agent.service', 'tailscaled.service')
    binary = '/opt/homelab-rehearsal/k3s'
    Path(binary).parent.mkdir(mode=0o700, exist_ok=True)
    require(not Path(binary).exists(), 'Rehearsal binary already exists')
    shutil.copy2(stage / 'extras/k3s', binary)
    data.mkdir(mode=0o700, parents=True)
    run('cp', '-a', str(server), str(data / 'server'))
    run('install', '-d', '-m', '0700', '/etc/rancher/node')
    run('cp', '-a', str(stage / 'host/etc/rancher/node/password'), '/etc/rancher/node/password')
    run('ip', 'link', 'add', 'rehearsal0', 'type', 'dummy')
    run('ip', 'address', 'add', address + '/32', 'dev', 'rehearsal0')
    run('ip', 'link', 'set', 'rehearsal0', 'up')
    require(not subprocess.check_output(['ip', 'route', 'show', 'default']), 'Unexpected default route')
    kubeconfig = '/run/homelab-rehearsal-kubeconfig'
    unit = 'homelab-rehearsal-api'
    encryption = ('--secrets-encryption',) if (server / 'cred/encryption-config.json').is_file() else ()
    run('systemd-run', '--unit=' + unit, '-p', 'UMask=0077', binary, 'server',
        *encryption, '--data-dir', str(data), '--node-name', node, '--node-ip', address, '--advertise-address', address,
        '--disable-agent', '--disable-scheduler', '--disable-controller-manager', '--disable-cloud-controller',
        '--disable-helm-controller', '--disable-network-policy', '--write-kubeconfig', kubeconfig)
    kubectl = [binary, 'kubectl', '--kubeconfig', kubeconfig, '--context', 'default']
    for _ in range(90):
        result = subprocess.run(kubectl + ['get', '--raw', '/readyz'], capture_output=True, timeout=15)
        if result.returncode == 0 and result.stdout.strip() == b'ok':
            break
        time.sleep(2)
    else:
        raise RuntimeError('Restored API server failed readiness')
    live = json.loads(subprocess.check_output(kubectl + ['get', 'node', node, '-o', 'json']))
    require(live['metadata']['uid'] == captured[0]['metadata']['uid'], 'Recovered node UID differs')
    print('Restored API ready. Captured node UID matches. Kubelet and scheduler remain stopped.')


if __name__ == '__main__':
    main()
