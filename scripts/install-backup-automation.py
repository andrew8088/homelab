#!/usr/bin/env python3
"""Install a content-addressed backup release. Timers remain disabled."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
FILES = ['backupctl.py', 'backup_fs.py', 'backup_policy.py', 'incremental-bulk-backup.py',
         'manual-recovery-backup.py', 'isolated-backup-restore.py', 'backup_image_archive.py', 'artifacts_backup.py']


def ssh(host, script, data=None):
    p = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', host, script],
                       input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode:
        raise RuntimeError(f'{host}: installation step failed; output withheld')
    return p.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-ref', help='Archive only this reviewed Git commit; exclude local/untracked work')
    args = parser.parse_args()
    os.umask(0o077)
    source_revision = None
    if args.source_ref:
        source_revision = subprocess.check_output(['git', 'rev-parse', '--verify', args.source_ref + '^{commit}'], cwd=ROOT, text=True).strip()
        for name in [*FILES, 'install-backup-automation.py']:
            committed = subprocess.check_output(['git', 'show', source_revision + ':scripts/' + name], cwd=ROOT)
            if committed != (ROOT / 'scripts' / name).read_bytes():
                raise RuntimeError('Installed tooling differs from the reviewed source commit')
    artifacts = {}
    for name in FILES:
        artifacts[name] = (ROOT / 'scripts' / name).read_bytes()
    units = {
        'homelab-nightly-backup.service': '''[Unit]
Description=Verified homelab app and bulk backups
RequiresMountsFor=/mnt/primary /mnt/backup
After=network-online.target k3s.service
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/homelab-backup nightly --scheduled
TimeoutStartSec=infinity
TimeoutStopSec=12min
KillMode=mixed
Nice=10
IOSchedulingClass=best-effort
IOSchedulingPriority=7
UMask=0077
Environment=PYTHONDONTWRITEBYTECODE=1
''',
        'homelab-nightly-backup.timer': '''[Unit]
Description=Nightly homelab backup (Toronto)
[Timer]
OnCalendar=*-*-* 02:00:00 America/Toronto
OnCalendar=*-*-* 03:00:00 America/Toronto
Persistent=true
Unit=homelab-nightly-backup.service
[Install]
WantedBy=timers.target
''',
        'homelab-backup-scrub.service': '''[Unit]
Description=Full independent backup checksum scrub
RequiresMountsFor=/mnt/backup
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/homelab-backup scrub --scheduled
TimeoutStartSec=infinity
Nice=15
IOSchedulingClass=best-effort
IOSchedulingPriority=7
UMask=0077
Environment=PYTHONDONTWRITEBYTECODE=1
''',
        'homelab-backup-scrub.timer': '''[Unit]
Description=Monthly full checksum scrub (Toronto)
[Timer]
OnCalendar=*-*-01 12:00:00 America/Toronto
Persistent=true
Unit=homelab-backup-scrub.service
[Install]
WantedBy=timers.target
''',
        'homelab-backup-recovery.service': '''[Unit]
Description=Recover workloads paused by interrupted backups
After=k3s.service
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/homelab-backup recover
TimeoutStartSec=15min
UMask=0077
Environment=PYTHONDONTWRITEBYTECODE=1
''',
        'homelab-backup-recovery.timer': '''[Unit]
Description=Watch backup interruption journal
[Timer]
OnBootSec=3min
OnUnitInactiveSec=1min
Unit=homelab-backup-recovery.service
[Install]
WantedBy=timers.target
''',
        'homelab-backup-restore-test.service': '''[Unit]
Description=Isolated database and Lira restore rehearsal
RequiresMountsFor=/mnt/primary /mnt/backup
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/homelab-backup restore-test --scheduled
TimeoutStartSec=3h
TimeoutStopSec=12min
KillMode=mixed
Nice=10
UMask=0077
Environment=PYTHONDONTWRITEBYTECODE=1
''',
        'homelab-backup-restore-test.timer': '''[Unit]
Description=Monthly isolated application/database restore
[Timer]
OnCalendar=*-*-15 12:00:00 America/Toronto
Persistent=true
Unit=homelab-backup-restore-test.service
[Install]
WantedBy=timers.target
'''
    }
    artifacts.update({name: value.encode() for name, value in units.items()})
    digest = hashlib.sha256(b''.join(name.encode() + b'\0' + artifacts[name] for name in sorted(artifacts))).hexdigest()
    release = 'automation-' + digest[:16]
    artifacts['RELEASE.json'] = json.dumps({'release': release, 'sha256': digest,
        'files': {name: hashlib.sha256(value).hexdigest() for name, value in artifacts.items()}}, indent=2).encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
        for name, value in artifacts.items():
            info = tarfile.TarInfo(name)
            info.mode = 0o500 if name.endswith('.py') else 0o400
            info.size = len(value)
            archive.addfile(info, io.BytesIO(value))
    install = f'''sudo -n python3 -c '
import sys,tarfile,pathlib,os,subprocess,io,json,hashlib
assert os.path.ismount("/mnt/primary")
assert subprocess.check_output(["findmnt","-rn","-o","UUID","--target","/mnt/primary"],text=True).strip()=="d086f758-5c91-41d4-84a6-0aa7d89a411d"
root=pathlib.Path("/usr/local/lib/homelab-backup"); root.mkdir(mode=0o700,exist_ok=True)
release=root/"releases"/"{release}"
data=sys.stdin.buffer.read()
def validate(path):
 manifest=json.loads((path/"RELEASE.json").read_text())
 assert manifest["sha256"]=="{digest}"
 for name,sha in manifest["files"].items():
  p=path/name
  assert p.is_file() and not p.is_symlink() and hashlib.sha256(p.read_bytes()).hexdigest()==sha
 payload=b"".join(name.encode()+bytes([0])+(path/name).read_bytes() for name in sorted(manifest["files"]))
 assert hashlib.sha256(payload).hexdigest()==manifest["sha256"]
if not release.exists():
 release.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
 pending=release.with_name(".incomplete-"+release.name+"-"+str(os.getpid()))
 pending.mkdir(mode=0o700)
 with tarfile.open(fileobj=io.BytesIO(data),mode="r:gz") as t:
  for m in t.getmembers():
   assert pathlib.PurePosixPath(m.name).name==m.name and m.isfile()
  t.extractall(pending,filter="data")
 validate(pending)
 for p in pending.iterdir():
  with p.open("rb") as stream: os.fsync(stream.fileno())
 os.rename(pending,release)
 fd=os.open(release.parent,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)
validate(release)
for path in release.glob("*.service"):
 target=pathlib.Path("/etc/systemd/system")/path.name; target.write_bytes(path.read_bytes());target.chmod(0o644)
for path in release.glob("*.timer"):
 target=pathlib.Path("/etc/systemd/system")/path.name; target.write_bytes(path.read_bytes());target.chmod(0o644)
temporary=root/"current.new"
if temporary.is_symlink(): temporary.unlink()
temporary.symlink_to(release);os.replace(temporary,root/"current")
wrapper=pathlib.Path("/usr/local/sbin/homelab-backup")
wrapper.write_text("#!/bin/sh"+chr(10)+"export PYTHONDONTWRITEBYTECODE=1"+chr(10)+"exec /usr/bin/python3 /usr/local/lib/homelab-backup/current/backupctl.py "+chr(34)+"$@"+chr(34)+chr(10))
wrapper.chmod(0o700)
subprocess.run(["systemctl","daemon-reload"],check=True)
print("{release}")
' '''
    print(ssh('k', install, buffer.getvalue()).decode().strip())
    # Archive only repository files (including this uncommitted approved work),
    # never private reports, ignored secrets, or .git internals.
    names = [] if source_revision else subprocess.check_output(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=ROOT).split(b'\0')
    with tempfile.TemporaryDirectory(prefix='homelab-release-') as td:
        path = Path(td) / 'repository.tar.gz'
        if source_revision:
            with path.open('wb') as stream:
                subprocess.run(['git', 'archive', '--format=tar.gz', source_revision], cwd=ROOT, stdout=stream, check=True)
        else:
            with tarfile.open(path, 'w:gz') as tar:
                for name in names:
                    if name:
                        p = ROOT / os.fsdecode(name)
                        if p.is_file() or p.is_symlink():
                            tar.add(p, arcname=os.fsdecode(name), recursive=False)
        info = {'git_head': source_revision or subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                'dirty': False if source_revision else bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT)),
                'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'backup_release': release}
        info['archive'] = 'repository-' + info['sha256'] + '.tar.gz'
        ssh('k', "sudo -n install -d -m 700 /mnt/primary/.homelab-backup-artifacts")
        temporary = '/mnt/primary/.homelab-backup-artifacts/' + info['archive'] + '.new'
        ssh('k', "sudo -n sh -c 'umask 077; cat > " + temporary + "'", path.read_bytes())
        import shlex
        publish = '''import pathlib,hashlib,json,os,sys
root=pathlib.Path('/mnt/primary/.homelab-backup-artifacts');info=json.load(sys.stdin)
name=info['archive'];assert name=='repository-'+info['sha256']+'.tar.gz'
temporary=root/(name+'.new');assert hashlib.sha256(temporary.read_bytes()).hexdigest()==info['sha256']
with temporary.open('rb') as stream:os.fsync(stream.fileno())
target=root/name
if target.exists():
 assert hashlib.sha256(target.read_bytes()).hexdigest()==info['sha256'];temporary.unlink()
else:os.rename(temporary,target)
pointer=root/'repository.json.new'
with pointer.open('w') as stream:os.fchmod(stream.fileno(),0o600);json.dump(info,stream);stream.flush();os.fsync(stream.fileno())
os.replace(pointer,root/'repository.json')
fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)
'''
        ssh('k', 'sudo -n python3 -c ' + shlex.quote(publish), json.dumps(info).encode())
    print('Installed; backup schedules and pruning were not enabled.')


if __name__ == '__main__':
    main()
