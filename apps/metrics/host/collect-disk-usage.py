#!/usr/bin/env python3
"""Hourly, metadata-only directory accounting. Never read file contents."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

DRIVES = {
    'primary': ('/mnt/primary', 'd086f758-5c91-41d4-84a6-0aa7d89a411d'),
    'backup': ('/mnt/backup', '0a9b9252-ee36-4fd4-94f9-72c2de8e49e8'),
    'vault': ('/mnt/vault', 'c74c20bf-0406-4e09-9280-443c249aae6b'),
}
OUT = Path('/var/lib/homelab-disk-usage')
DEPTH = 10
SCAN_TIMEOUT = 300
BACKUP_LOCK = Path('/run/lock/homelab-backup-operation.lock')


def identity(mount, uuid):
    result = subprocess.run(['findmnt', '-rn', '-o', 'UUID', '--mountpoint', mount],
                            capture_output=True, text=True, check=False)
    if result.returncode or result.stdout.strip() != uuid:
        raise RuntimeError('Expected filesystem is not mounted')
    info = os.stat(mount, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        raise RuntimeError('Mount is not a directory')
    return info.st_dev, info.st_ino


def nested_mounts(root):
    # Also exclude same-device bind mounts, which a device-number check misses.
    def unescape(value):
        return re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), value)
    return {unescape(line.split()[4]) for line in Path('/proc/self/mountinfo').read_text().splitlines()
            if unescape(line.split()[4]).startswith(root + '/')}


def common_parent(a, b):
    length = 0
    for left, right in zip(a, b):
        if left != right:
            break
        length += 1
    return a[:length]


def walk(root, exclusions=()):
    """Attribute multiply linked inodes to their nearest displayed common parent."""
    root = os.fspath(root)
    device = os.stat(root).st_dev
    direct, linked, seen_dirs = {}, {}, set()
    changed = 0

    def ensure(parts):
        parts = parts[:DEPTH]
        for depth in range(len(parts) + 1):
            direct.setdefault(parts[:depth], 0)
        return parts

    def account(info, parent):
        parent = ensure(parent)
        size = info.st_blocks * 512
        if info.st_nlink > 1 and not stat.S_ISDIR(info.st_mode):
            key = info.st_dev, info.st_ino
            if key in linked:
                previous = linked[key]
                if previous[1] != size:
                    raise RuntimeError('Shared inode changed size during scan')
                previous[0] = common_parent(previous[0], parent)
                previous[2] += 1
            else:
                linked[key] = [parent, size, 1]
        else:
            direct[parent] += size

    def onerror(error):
        nonlocal changed
        if isinstance(error, FileNotFoundError):
            changed += 1
        else:
            raise error

    for path, dirs, files, fd in os.fwalk(root, follow_symlinks=False, onerror=onerror):
        info = os.fstat(fd)
        key = info.st_dev, info.st_ino
        if info.st_dev != device or key in seen_dirs:
            dirs[:] = []
            continue
        seen_dirs.add(key)
        relative = os.path.relpath(path, root)
        parts = () if relative == '.' else tuple(relative.split('/'))
        account(info, parts)
        for name in list(dirs) + files:
            try:
                entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                changed += 1
                if name in dirs:
                    dirs.remove(name)
                continue
            if entry.st_dev != device or os.path.join(path, name) in exclusions:
                if name in dirs:
                    dirs.remove(name)
                continue
            if stat.S_ISDIR(entry.st_mode):
                continue
            if name in dirs:  # A symlink to a directory; never traverse its target.
                dirs.remove(name)
            account(entry, parts)
        dirs.sort()

    shared = {}
    for parent, size, occurrences in linked.values():
        if occurrences > 1:
            shared[parent] = shared.get(parent, 0) + size
        else:
            direct[parent] += size
    totals = {parts: value + shared.get(parts, 0) for parts, value in direct.items()}
    for parts in sorted(totals, key=len, reverse=True):
        if parts:
            totals[parts[:-1]] += totals[parts]
    rows = []
    for parts in sorted(totals):
        relative = '/' + '/'.join(parts)
        parent = 'directory:/' + '/'.join(parts[:-1]) if parts else ''
        row = dict(id='directory:' + relative, parent=parent, name=parts[-1] if parts else '/',
                   path=root + (relative if parts else ''), depth=len(parts), kind='directory',
                   bytes=totals[parts], direct_bytes=direct[parts], shared_bytes=shared.get(parts, 0))
        rows.append(row)
        if len(parts) < DEPTH:
            for kind, label, value in (('contents', 'Files & directory metadata', direct[parts]),
                                       ('shared', 'Shared hard-linked data', shared.get(parts, 0))):
                if value:
                    rows.append(dict(id=kind + ':' + relative, parent=row['id'], name=label,
                                     path=row['path'], depth=len(parts) + 1, kind=kind, bytes=value,
                                     direct_bytes=0, shared_bytes=value if kind == 'shared' else 0))
    return dict(rows=rows, directory_bytes=totals[()], changed_entries=changed)


def scan(drive):
    mount, uuid = DRIVES[drive]
    before = identity(mount, uuid)
    started = time.time()
    data = walk(mount, nested_mounts(mount))
    if identity(mount, uuid) != before:
        raise RuntimeError('Filesystem identity changed during scan')
    fs = os.statvfs(mount)
    data.update(version=1, max_depth=DEPTH, drive=drive, mountpoint=mount, status='ok', attempted_at=started,
                last_success=time.time(), duration_seconds=round(time.time() - started, 2),
                capacity_bytes=fs.f_blocks * fs.f_frsize,
                used_bytes=(fs.f_blocks - fs.f_bfree) * fs.f_frsize,
                available_bytes=fs.f_bavail * fs.f_frsize,
                reserved_bytes=(fs.f_bfree - fs.f_bavail) * fs.f_frsize, error='')
    # This is a live metadata scan, not a frozen filesystem image. Keep signed
    # reconciliation differences rather than silently clamping an overcount.
    data['unattributed_bytes'] = data['used_bytes'] - data['directory_bytes']
    return data


def publish(path, data):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as out:
        try:
            json.dump(data, out, separators=(',', ':'), allow_nan=False)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
            os.fchmod(out.fileno(), 0o644)
        except BaseException:
            os.unlink(out.name)
            raise
    os.replace(out.name, path)


def previous(path, drive):
    if path.exists():
        return json.loads(path.read_text())
    return dict(version=1, drive=drive, mountpoint=DRIVES[drive][0], rows=[], last_success=0)


def index_snapshot(drive, data):
    """Publish a read-only directory index; keep the status JSON small."""
    meta = {key: value for key, value in data.items() if key != 'rows'}
    meta['directory_entries'] = len(data['rows'])
    fd, filename = tempfile.mkstemp(prefix=drive + '-', suffix='.sqlite', dir=OUT)
    os.close(fd)
    try:
        db = sqlite3.connect(filename)
        try:
            db.execute('CREATE TABLE directory (id TEXT PRIMARY KEY, parent TEXT, name TEXT, path TEXT, '
                       'depth INTEGER, kind TEXT, bytes INTEGER, direct_bytes INTEGER, shared_bytes INTEGER)')
            columns = ('id', 'parent', 'name', 'path', 'depth', 'kind', 'bytes', 'direct_bytes', 'shared_bytes')
            db.executemany('INSERT INTO directory VALUES (?,?,?,?,?,?,?,?,?)',
                           (tuple(row.get(key, 0 if key.endswith('bytes') else '') for key in columns)
                            for row in data['rows']))
            db.execute('CREATE INDEX directory_children ON directory(parent, bytes DESC, id)')
            db.execute('CREATE INDEX directory_sizes ON directory(bytes DESC, id)')
            db.execute('CREATE TABLE metadata (json TEXT)')
            db.execute('INSERT INTO metadata VALUES (?)', (json.dumps(meta),))
            db.commit()
        finally:
            db.close()
        os.chmod(filename, 0o644)
        os.replace(filename, OUT / (drive + '.sqlite'))
    finally:
        if os.path.exists(filename):
            os.unlink(filename)
    return meta


def backup_active():
    # Probe only: holding this lock could cause a scheduled backup to fail.
    # Open read-only so this works under ProtectSystem=strict too. flock on a
    # local Linux file does not require a writable file descriptor.
    try:
        lock = BACKUP_LOCK.open('rb')
    except FileNotFoundError:
        return False
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def collect():
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / 'collector.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for drive, (mount, uuid) in DRIVES.items():
            path = OUT / (drive + '.json')
            data = previous(path, drive)
            data.update(attempted_at=time.time(), error='')
            try:
                identity(mount, uuid)
            except RuntimeError:
                data.update(status='offline', error='Expected filesystem is not mounted')
            else:
                if backup_active():
                    data.update(status='skipped', error='Backup operation is running')
                else:
                    try:
                        result = subprocess.run([sys.executable, '-B', __file__, '--scan', drive],
                                                capture_output=True, timeout=SCAN_TIMEOUT, check=True)
                        data = json.loads(result.stdout)
                    except subprocess.TimeoutExpired:
                        data.update(status='error', error='Scan exceeded five-minute budget')
                    except (subprocess.CalledProcessError, ValueError) as error:
                        data.update(status='error', error='Scan failed; inspect collector journal')
                        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
                            print(error.stderr.decode(errors='replace'), file=sys.stderr)
            publish(path, data)
            print(json.dumps({k: data.get(k) for k in ('drive', 'status', 'duration_seconds', 'error')}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scan', choices=DRIVES)
    parser.add_argument('--index-existing', action='store_true', help='Migrate existing JSON snapshots without rescanning')
    args = parser.parse_args()
    if args.index_existing:
        with open(OUT / 'collector.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for drive in DRIVES:
                path = OUT / (drive + '.json')
                data = previous(path, drive)
                if data.get('rows'):
                    publish(path, index_snapshot(drive, data))
                    del data
    elif args.scan:
        started = time.monotonic()
        data = scan(args.scan)
        meta = index_snapshot(args.scan, data)
        meta['duration_seconds'] = round(time.monotonic() - started, 2)
        print(json.dumps(meta, separators=(',', ':')))
    else:
        collect()
