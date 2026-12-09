#!/usr/bin/env python3
"""Install a VM201-only, forced-command read-only SSH credential."""
import base64
import importlib.util
from pathlib import Path
import shlex

spec = importlib.util.spec_from_file_location('installer', Path(__file__).with_name('install-backup-automation.py'))
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
ssh = installer.ssh


def python(host, code, root=False):
    return ssh(host, ('sudo -n ' if root else '') + 'python3 -c ' + shlex.quote(code))


def main():
    key = python('k', '''import pathlib,subprocess
p=pathlib.Path('/etc/homelab-backup/proxmox_config_ed25519')
p.parent.mkdir(mode=0o700,exist_ok=True)
if not p.exists(): subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-C','homelab-backup-readonly-vm201','-f',str(p)],check=True)
p.chmod(0o600)
print(p.with_suffix('.pub').read_text().strip())
''', True).decode().strip()
    if not key.startswith('ssh-ed25519 ') or '\n' in key:
        raise RuntimeError('Unexpected backup public key')
    exporter = '''#!/usr/bin/python3
import json,subprocess,datetime
def output(args): return subprocess.check_output(args,text=True)
print(json.dumps({'vmid':201,'hostname':output(['hostname']).strip(),
 'time_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),
 'config':output(['qm','config','201']),
 'storage':output(['pvesm','status']),
 'block_devices':json.loads(output(['lsblk','-J','-b','-o','NAME,SIZE,FSTYPE,LABEL,UUID,MOUNTPOINTS']))}))
'''
    prefix = 'restrict,command="/usr/local/sbin/homelab-export-vm201" '
    code = f'''import pathlib,fcntl
p=pathlib.Path('/usr/local/sbin/homelab-export-vm201');p.write_bytes({exporter.encode()!r});p.chmod(0o500)
key={key!r};line={prefix!r}+key
p=pathlib.Path('/root/.ssh/authorized_keys')
with p.open('a+') as stream:
 fcntl.flock(stream,fcntl.LOCK_EX);stream.seek(0);old=stream.read()
 matching=[x for x in old.splitlines() if key.split()[1] in x]
 assert not matching or matching==[line], 'Existing key has different restrictions'
 if not matching: stream.write(('' if not old or old.endswith(chr(10)) else chr(10))+line+chr(10));stream.flush()
print(pathlib.Path('/etc/ssh/ssh_host_ed25519_key.pub').read_text().split()[0]+' '+pathlib.Path('/etc/ssh/ssh_host_ed25519_key.pub').read_text().split()[1])
'''
    public_host_key = python('pm', code).decode().strip()
    if not public_host_key.startswith('ssh-ed25519 ') or '\n' in public_host_key:
        raise RuntimeError('Unexpected Proxmox public host key')
    python('k', f'''import pathlib,subprocess,json
p=pathlib.Path('/etc/homelab-backup/proxmox_known_hosts');p.write_text('192.168.0.100 '+{public_host_key!r}+'\\n');p.chmod(0o600)
result=subprocess.run(['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','IdentitiesOnly=yes','-o','UserKnownHostsFile='+str(p),'-i','/etc/homelab-backup/proxmox_config_ed25519','root@192.168.0.100','homelab-config-export'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30)
assert result.returncode==0,'Read-only host export failed'
assert json.loads(result.stdout)['vmid']==201
print('Read-only VM201 host export verified; no configuration contents printed.')
''', True)
    print('Installed and tested restricted host configuration access.')


if __name__ == '__main__':
    main()
