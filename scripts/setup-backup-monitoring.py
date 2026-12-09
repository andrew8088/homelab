#!/usr/bin/env python3
"""Save preconfigured Healthchecks ping IDs in 1Password and on the VM.

Run in the user's Terminal with working 1Password CLI access. Set up and verify
the email integration in Healthchecks.io first; no account secrets go in Git.
This helper does not certify email delivery or enable backup schedules.
"""
import getpass
import argparse
import json
from pathlib import Path
import os
import stat
import re
import subprocess
import sys

CHECKS = ['app', 'bulk', 'verification', 'restore', 'vault', 'backup-space']


def private(args, data=None):
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if result.returncode:
        raise RuntimeError('Private setup command failed; command output withheld')
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config-file', type=Path, help='Read identifiers from a private local setup file instead of prompting')
    args = parser.parse_args()
    checks = {}
    if args.config_file:
        s = args.config_file.lstat()
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or stat.S_IMODE(s.st_mode) != 0o600:
            raise RuntimeError('Setup file must be owned by you and mode 0600')
        checks = json.loads(args.config_file.read_text())['checks']
    for name in CHECKS:
        value = (checks[name] if args.config_file else getpass.getpass(name + ' Healthchecks ping URL (hidden): ')).strip().removeprefix('https://hc-ping.com/').rstrip('/')
        if not re.fullmatch(r'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}', value):
            raise RuntimeError('Invalid ping URL or UUID')
        checks[name] = value
    fs = [{'id': name, 'label': name, 'type': 'CONCEALED', 'value': value} for name, value in checks.items()]
    item = {'title': 'homelab-backup-monitoring', 'category': 'SECURE_NOTE',
            'tags': ['homelab-backup'], 'fields': fs}
    # Refuse accidental replacement: changing an existing setup needs review.
    existing = json.loads(private(['op', 'item', 'list', '--vault', 'homelab', '--format=json']))
    matching = [i for i in existing if i['title'] == item['title']]
    if len(matching) > 1:
        raise RuntimeError('Multiple matching monitoring items need review')
    saved = matching[0] if matching else json.loads(private(['op', 'item', 'create', '--vault', 'homelab', '--format=json'], json.dumps(item).encode()))
    reread = json.loads(private(['op', 'item', 'get', saved['id'], '--vault', 'homelab', '--format=json']))
    observed = {f.get('label', f['id']): f.get('value') for f in reread['fields']}
    if not all(observed.get(name) == value for name, value in checks.items()):
        raise RuntimeError('1Password readback failed')
    code = '''import json,sys,pathlib,os
p=pathlib.Path('/etc/homelab-backup/monitoring.json')
p.parent.mkdir(mode=0o700,exist_ok=True)
data=json.load(sys.stdin)
if p.exists(): assert json.loads(p.read_text())['checks']==data['checks'],'Existing identifiers differ'
temporary=p.with_name(p.name+'.new')
fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'w') as stream: json.dump(data,stream);stream.flush();os.fsync(stream.fileno())
os.replace(temporary,p)
'''
    import shlex
    private(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', 'k',
             'sudo -n python3 -c ' + shlex.quote(code)],
            json.dumps({'checks': checks, 'onepassword_item': saved['id']}).encode())
    print('Saved and read back in 1Password; installed root-only on the VM. Alert delivery still needs testing.')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('Monitoring setup did not complete; secrets and private output withheld.', file=sys.stderr)
        raise SystemExit(1)
