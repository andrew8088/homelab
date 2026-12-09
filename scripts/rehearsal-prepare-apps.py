#!/usr/bin/env python3
"""Prepare application data and exact offline images before releasing workloads."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import uuid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('guest_uuid', type=uuid.UUID)
    parser.add_argument('stage', type=Path)
    parser.add_argument('phase', choices=['files', 'images'])
    args = parser.parse_args()
    if uuid.UUID(Path('/sys/class/dmi/id/product_uuid').read_text().strip()) != args.guest_uuid:
        raise RuntimeError('Rehearsal guest identity mismatch')
    if any((nic / 'device').exists() for nic in Path('/sys/class/net').iterdir()):
        raise RuntimeError('Unexpected physical network interface')
    stage = args.stage
    if args.phase == 'files':
        root = Path('/mnt/primary/k3s-storage')
        if root.exists():
            raise RuntimeError('Recovery target already exists')
        root.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['cp', '-a', '--reflink=auto', str(stage / 'files'), str(root)], check=True)
        for name in ['files', 'files/media', 'audiobooks', 'ebooks']:
            (root / name).mkdir(parents=True, exist_ok=True)
        backups = Path('/mnt/backup/kept')
        backups.mkdir(parents=True, exist_ok=False)
        shutil.chown(backups, user=10001, group=10001)
        database = root / 'kept-postgres'
        database.mkdir(mode=0o700)
        shutil.chown(database, user=999, group=999)
        print('Captured files restored and excluded mount points prepared on the disposable filesystem')
        return

    sys.dont_write_bytecode = True
    from backup_image_archive import image_reference

    k3s = '/opt/homelab-rehearsal/k3s'
    ctr = [k3s, 'ctr', 'images']
    for archive in [stage / 'extras/container-images.tar', *sorted((stage / 'extras').glob('registry-image-*.tar'))]:
        subprocess.run([*ctr, 'import', '--local', '--no-unpack', '--platform', 'linux/amd64', str(archive)],
                       stdout=subprocess.DEVNULL, check=True)
    listing = subprocess.check_output([*ctr, 'list'], text=True).splitlines()[1:]
    images = {fields[0]: fields[2] for line in listing if (fields := line.split())}
    by_digest = {digest: name for name, digest in images.items()}
    deployments = json.loads((stage / 'cluster/deployments.json').read_text())['items']
    pinned = set()
    for deployment in deployments:
        if deployment['metadata']['namespace'] in ['current', 'tailscale']:
            continue
        pod = deployment['spec']['template']['spec']
        for container in [*pod.get('initContainers', []), *pod['containers']]:
            value = container['image']
            if '@' in value:
                pinned.add(image_reference(value))
    for canonical in sorted(pinned):
        digest = canonical.split('@')[1]
        if images.get(canonical) == digest:
            continue
        if canonical in images or digest not in by_digest:
            raise RuntimeError('Missing or mismatched pin ' + canonical)
        subprocess.run([*ctr, 'tag', by_digest[digest], canonical], stdout=subprocess.DEVNULL, check=True)
    print(f'All image archives imported and {len(pinned)} application digest aliases verified')


if __name__ == '__main__':
    main()
