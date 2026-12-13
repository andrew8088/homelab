#!/usr/bin/env python3
"""Stage a released git archive and image-bound receipt for encrypted recovery."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import tarfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='k')
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args()
    info = json.loads(args.receipt.read_text())
    if not re.fullmatch(r'docker.io/library/artifacts@sha256:[0-9a-f]{64}', info['image_reference']):
        raise RuntimeError('Invalid released image reference')
    if not re.fullmatch(r'[0-9a-f]{40}', info['git_revision']):
        raise RuntimeError('Invalid source revision')
    with tarfile.open(args.archive) as archive:
        if archive.pax_headers.get('comment') != info['git_revision']:
            raise RuntimeError('Archive does not identify the released Git commit')
        names = set(archive.getnames())
        if not {'go.mod', 'go.sum', 'cmd/artifacts/main.go', 'web/viewer.ts', 'migrations/001_library.sql'} <= names:
            raise RuntimeError('Incomplete application recovery source')
        for entry in archive.getmembers():
            path = Path(entry.name)
            if path.is_absolute() or '..' in path.parts or not (entry.isfile() or entry.isdir()):
                raise RuntimeError('Unsafe application recovery archive member')
    data = args.archive.read_bytes()
    info['sha256'] = hashlib.sha256(data).hexdigest()
    info['archive'] = 'artifacts-source-' + info['sha256'] + '.tar'
    # All remote names are derived from validated hashes, never user filenames.
    script = r'''
import hashlib,json,os,pathlib,subprocess,sys
info=json.loads(sys.argv[1]);root=pathlib.Path('/mnt/primary/.homelab-backup-artifacts/artifacts')
assert subprocess.check_output(['findmnt','-rn','-o','UUID','--target','/mnt/primary'],text=True).strip()=='d086f758-5c91-41d4-84a6-0aa7d89a411d'
root.mkdir(mode=0o700,parents=True,exist_ok=True)
data=sys.stdin.buffer.read();assert hashlib.sha256(data).hexdigest()==info['sha256']
name=root/info['archive']
if name.exists():assert name.is_file() and not name.is_symlink() and hashlib.sha256(name.read_bytes()).hexdigest()==info['sha256']
else:
 fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
 with os.fdopen(fd,'wb') as stream:stream.write(data);stream.flush();os.fsync(stream.fileno())
receipt=root/(info['image_reference'].split(':')[-1]+'.json')
value=json.dumps(info,sort_keys=True).encode()
if receipt.exists():assert receipt.is_file() and not receipt.is_symlink() and receipt.read_bytes()==value
else:
 fd=os.open(receipt,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
 with os.fdopen(fd,'wb') as stream:stream.write(value);stream.flush();os.fsync(stream.fileno())
fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)
print('Staged image-bound Artifacts recovery source')
'''
    command = shlex.join(['sudo', '-n', 'python3', '-c', script, json.dumps(info)])
    subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', args.host, command],
                   input=data, check=True, timeout=60)


if __name__ == '__main__':
    main()
