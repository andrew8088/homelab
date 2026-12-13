#!/usr/bin/env python3
"""Resolve an imported local image, install its digest alias, and update its manifest."""
import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess


REMOTE = r'''
import json,re,subprocess,sys,time
app,expected=sys.argv[1:]
assert re.fullmatch(r'[a-z][a-z0-9-]*',app)
source='docker.io/library/'+app+':latest'
def run(*args):return subprocess.check_output(args,text=True)
rows=[line.split() for line in run('k3s','ctr','images','list').splitlines()[1:]]
row=next(r for r in rows if r[0]==source)
digest=row[2]
assert re.fullmatch(r'sha256:[0-9a-f]{64}',digest)
manifest=json.loads(run('k3s','ctr','content','get',digest))
image_id=manifest['config']['digest']
assert image_id==expected, 'Imported image does not match the expected image ID'
reference='docker.io/library/'+app+'@'+digest
existing=next((r for r in rows if r[0]==reference),None)
if existing:assert existing[2]==digest
else:subprocess.check_call(['k3s','ctr','images','tag',source,reference],stdout=subprocess.DEVNULL)
for attempt in range(20):
 try:
  info=json.loads(run('k3s','crictl','inspecti',reference))
  assert info['status']['id']==expected
  break
 except subprocess.CalledProcessError:
  time.sleep(0.5)
else:raise RuntimeError('Digest reference is not available to Kubernetes')
print(json.dumps({'reference':reference,'image_id':image_id}))
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', choices=['bible', 'lira', 'questionable', 'artifacts'])
    parser.add_argument('--host', default='k')
    parser.add_argument('--expected-image-id', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', args.expected_image_id):
        parser.error('Expected image ID must be a complete SHA-256 digest')
    command = shlex.join(['sudo', '-n', 'python3', '-c', REMOTE, args.app, args.expected_image_id])
    result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', args.host, command],
                            check=True, capture_output=True, text=True, timeout=60)
    image = json.loads(result.stdout)
    reference = image['reference']
    if (image['image_id'] != args.expected_image_id or not re.fullmatch(
            r'docker\.io/library/' + args.app + r'@sha256:[0-9a-f]{64}', reference)):
        raise RuntimeError('Unexpected image resolution; manifest was not changed')
    manifest = Path(__file__).resolve().parents[1] / 'apps' / args.app / 'deployment.yaml'
    text = manifest.read_text()
    pattern = r'(?m)^([ \t]*image:[ \t]*)(?:docker\.io/library/)?' + args.app + r'(?::[^\s@]+)?(?:@sha256:[0-9a-f]{64})?[ \t]*$'
    updated, count = re.subn(pattern, lambda m: m[1] + reference, text)
    if count != 1:
        raise RuntimeError('Expected exactly one local app image; manifest was not changed')
    manifest.write_text(updated)
    print(f'Pinned {args.app}: {reference}')


if __name__ == '__main__':
    main()
