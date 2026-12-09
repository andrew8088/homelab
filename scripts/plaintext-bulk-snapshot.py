#!/usr/bin/env python3
"""Create and verify one manual plaintext snapshot; never prune existing backups."""
import argparse
import concurrent.futures
import ctypes
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import time

SOURCE = Path('/mnt/primary/k3s-storage')
DESTINATION = Path('/mnt/backup/homelab-bulk')
NAMES = ('files', 'audiobooks', 'ebooks')
UUIDS = {'/mnt/primary': 'd086f758-5c91-41d4-84a6-0aa7d89a411d',
         '/mnt/backup': '0a9b9252-ee36-4fd4-94f9-72c2de8e49e8'}
RESERVE = 100 * 2**30


def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def atomic_json(path, value):
    temporary = path.with_suffix('.tmp')
    with temporary.open('w') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def signature(path):
    s = path.lstat()
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def metadata(path):
    s = path.lstat()
    value = {'mode': stat.S_IMODE(s.st_mode), 'uid': s.st_uid, 'gid': s.st_gid,
             'mtime_ns': s.st_mtime_ns}
    if stat.S_ISREG(s.st_mode):
        value.update(type='file', size=s.st_size)
    elif stat.S_ISDIR(s.st_mode):
        value['type'] = 'directory'
    elif stat.S_ISLNK(s.st_mode):
        value.update(type='symlink', target=os.readlink(path))
    else:
        raise RuntimeError('Unsupported special file: ' + str(path))
    value['xattrs'] = {name: hashlib.sha256(os.getxattr(path, name, follow_symlinks=False)).hexdigest()
                      for name in sorted(os.listxattr(path, follow_symlinks=False))}
    return value


def scan(root):
    """Only descend through the three approved directories on one filesystem."""
    result = {}
    device = root.stat().st_dev
    pending = [root / name for name in reversed(NAMES)]
    while pending:
        path = pending.pop()
        s = path.lstat()
        if s.st_dev != device:
            raise RuntimeError('Nested filesystem refused: ' + str(path))
        relative = str(path.relative_to(root))
        result[relative] = metadata(path)
        if stat.S_ISDIR(s.st_mode):
            with os.scandir(path) as entries:
                pending.extend(sorted((Path(entry.path) for entry in entries), reverse=True))
    return result


class SourceChanged(RuntimeError):
    pass


def digest(path):
    before = signature(path)
    h = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        # Data is flushed before verification. Avoid verifying only cached writes.
        if hasattr(os, 'posix_fadvise'):
            os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        for block in iter(lambda: stream.read(8 * 2**20), b''):
            h.update(block)
    if before != signature(path):
        raise SourceChanged('File changed while reading: ' + str(path))
    return h.hexdigest(), before


def sync_filesystem(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.syncfs(fd) != 0:
            raise OSError(ctypes.get_errno(), 'Could not flush Backup filesystem')
    finally:
        os.close(fd)


class Snapshot:
    def __init__(self, run):
        self.run = run
        self.partial = DESTINATION / ('.incomplete-' + run)
        self.final = DESTINATION / run
        self.data = self.partial / 'data'
        self.state = {'run': run, 'plaintext': True, 'sources': [str(SOURCE / n) for n in NAMES],
                      'destination': str(self.final), 'started_utc': utc()}

    def progress(self, phase, **values):
        if phase != 'failed':
            self.state.pop('error', None)
        self.state.update(phase=phase, updated_utc=utc(), **values)
        atomic_json(self.partial / 'progress.json', self.state)

    def preflight(self, resume):
        if os.geteuid() != 0:
            raise RuntimeError('Run on the node as root')
        for mount, expected in UUIDS.items():
            if not os.path.ismount(mount):
                raise RuntimeError('Required filesystem is not mounted: ' + mount)
            actual = subprocess.check_output(['findmnt', '-rn', '-o', 'UUID', '--target', mount], text=True).strip()
            if actual != expected:
                raise RuntimeError('Filesystem UUID mismatch: ' + mount)
        self.devices = {mount: Path(mount).stat().st_dev for mount in UUIDS}
        for path in [SOURCE, *(SOURCE / n for n in NAMES)]:
            if path.resolve() != path or path.is_symlink() or not path.is_dir():
                raise RuntimeError('Unsafe source path: ' + str(path))
        if DESTINATION.is_symlink() or DESTINATION.resolve() != DESTINATION:
            raise RuntimeError('Unsafe destination root')
        if self.final.exists():
            raise RuntimeError('Completed snapshot already exists; refusing overwrite')
        DESTINATION.mkdir(mode=0o700, exist_ok=True)
        if self.partial.exists():
            if not resume or self.partial.is_symlink() or self.partial.resolve() != self.partial:
                raise RuntimeError('Incomplete snapshot exists; explicit resume required')
            previous = json.loads((self.partial / 'progress.json').read_text())
            if previous['run'] != self.run or previous['sources'] != self.state['sources']:
                raise RuntimeError('Resume record does not match approved sources')
            self.state = previous
        else:
            if resume:
                raise RuntimeError('No existing snapshot to resume')
            self.partial.mkdir(mode=0o700)
            self.data.mkdir(mode=0o700)
            shutil.copy2(Path(__file__), self.partial / 'snapshot-tool.py')
        self.progress('inventory')
        inventory = scan(SOURCE)
        allocated = sum(p.lstat().st_blocks * 512 for p in (SOURCE / r for r in inventory))
        required = allocated - sum(p.lstat().st_blocks * 512 for p in self.data.rglob('*') if not p.is_symlink())
        if shutil.disk_usage('/mnt/backup').free < max(0, required) + RESERVE:
            raise RuntimeError('Insufficient Backup space with 100 GiB reserve')
        self.state.update(source_files=sum(m['type'] == 'file' for m in inventory.values()),
                          source_bytes=sum(m.get('size', 0) for m in inventory.values()),
                          source_allocated_bytes=allocated)
        self.check_space()

    def check_space(self):
        for mount, device in self.devices.items():
            if not os.path.ismount(mount) or Path(mount).stat().st_dev != device:
                raise RuntimeError('Mounted filesystem changed: ' + mount)
        if shutil.disk_usage('/mnt/backup').free < RESERVE:
            raise RuntimeError('Stopped to preserve 100 GiB available on Backup')

    def copy(self, attempt):
        self.check_space()
        if self.partial.resolve() != self.partial or self.data.resolve() != self.data or self.final.exists():
            raise RuntimeError('Unsafe or already completed destination')
        args = ['rsync', '-aHAXS', '--numeric-ids', '--one-file-system', '--relative',
                '--modify-window=-1', '--partial', '--delete-delay', '--stats',
                '--info=progress2', '--outbuf=L', '--']
        args += [str(SOURCE) + '/./' + n for n in NAMES] + [str(self.data) + '/']
        self.progress('copying', copy_attempt=attempt)
        with (self.partial / f'copy-{attempt}.log').open('ab', buffering=0) as output:
            child = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT)
            try:
                while child.poll() is None:
                    self.check_space()
                    with (self.partial / f'copy-{attempt}.log').open('rb') as log:
                        log.seek(max(0, log.seek(0, 2) - 8192))
                        values = re.findall(rb'(?:^|[\r\n])\s*([\d,]+)\s+(\d+)%', log.read())
                    if values:
                        self.progress('copying', copied_bytes=int(values[-1][0].replace(b',', b'')))
                    time.sleep(10)
                if child.returncode not in [0, 24]:
                    raise RuntimeError(f'rsync failed with exit {child.returncode}; inspect private copy log')
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait(timeout=30)
        sync_filesystem(self.data)

    def verify(self):
        self.progress('checking-metadata')
        source = scan(SOURCE)
        destination = scan(self.data)
        if source != destination:
            raise SourceChanged('Source and copy metadata differ; another copy pass is needed')
        database = sqlite3.connect(self.partial / 'verified.sqlite')
        database.execute('CREATE TABLE IF NOT EXISTS verified (path TEXT PRIMARY KEY, source TEXT, destination TEXT, metadata TEXT, sha256 TEXT)')
        verified_files = 0
        verified_bytes = 0
        checked = 0
        last_progress = 0
        total_files = sum(m['type'] == 'file' for m in source.values())
        total_bytes = sum(m.get('size', 0) for m in source.values())
        hardlinks = {}
        destination_links = {}
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                for relative, expected in source.items():
                    a, b = SOURCE / relative, self.data / relative
                    sa, sb = signature(a), signature(b)
                    if metadata(a) != expected or metadata(b) != expected:
                        raise SourceChanged('Metadata changed during verification')
                    sha = None
                    if expected['type'] == 'file':
                        row = database.execute('SELECT source,destination,sha256 FROM verified WHERE path=?', (relative,)).fetchone()
                        if row and json.loads(row[0]) == sa and json.loads(row[1]) == sb:
                            sha = row[2]
                        else:
                            fa, fb = pool.submit(digest, a), pool.submit(digest, b)
                            ha, hashed_a = fa.result()
                            hb, hashed_b = fb.result()
                            if sa != hashed_a or sb != hashed_b:
                                raise SourceChanged('File changed before hashing')
                            if ha != hb:
                                raise RuntimeError('Content checksum mismatch: ' + relative)
                            sha = ha
                        inode_a, inode_b = tuple(sa[:2]), tuple(sb[:2])
                        if hardlinks.setdefault(inode_a, inode_b) != inode_b or destination_links.setdefault(inode_b, inode_a) != inode_a:
                            raise RuntimeError('Hard-link relationships differ')
                        verified_files += 1
                        verified_bytes += expected['size']
                    database.execute('INSERT OR REPLACE INTO verified VALUES (?,?,?,?,?)',
                                     (relative, json.dumps(sa), json.dumps(sb), json.dumps(expected), sha))
                    checked += 1
                    if time.monotonic() - last_progress > 15:
                        database.commit()
                        self.progress('verifying', verified_files=verified_files, verified_bytes=verified_bytes,
                                      total_files=total_files, total_bytes=total_bytes)
                        self.check_space()
                        last_progress = time.monotonic()
            database.commit()
            # Detect additions, removals and edits after an earlier file was hashed.
            self.progress('final-consistency-check')
            if scan(SOURCE) != source or scan(self.data) != source:
                raise SourceChanged('Directory contents changed during verification')
            for relative in source:
                row = database.execute('SELECT source,destination FROM verified WHERE path=?', (relative,)).fetchone()
                if json.loads(row[0]) != signature(SOURCE / relative) or json.loads(row[1]) != signature(self.data / relative):
                    raise SourceChanged('A previously verified file changed')
            manifest = self.partial / 'file-manifest.jsonl'
            with manifest.open('w') as stream:
                for relative in sorted(source):
                    row = database.execute('SELECT metadata,sha256 FROM verified WHERE path=?', (relative,)).fetchone()
                    stream.write(json.dumps({'path': relative, **json.loads(row[0]), 'sha256': row[1]}) + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            return {'files': verified_files, 'bytes': verified_bytes, 'entries': checked,
                    'manifest_sha256': digest(manifest)[0], 'content_hash': 'SHA-256',
                    'metadata_checked': ['type', 'mode', 'uid', 'gid', 'mtime_ns', 'size', 'xattrs/ACLs', 'symlink targets', 'hard-link relationships']}
        finally:
            database.close()

    def execute(self, resume):
        self.preflight(resume)
        for attempt in range(1, 5):
            self.copy(attempt)
            try:
                verified = self.verify()
                break
            except (SourceChanged, FileNotFoundError) as error:
                self.progress('source-changed-retrying', detail=str(error))
        else:
            raise RuntimeError('Sources did not stabilize; snapshot remains incomplete')
        sync_filesystem(self.partial)
        result = {**self.state, 'phase': 'complete', 'passed': True, 'completed_utc': utc(),
                  'verification': verified, 'backup_available_bytes': shutil.disk_usage('/mnt/backup').free,
                  'consistency': 'Live file copy with source-change detection and final metadata/signature checks; application databases use separate recovery backups.'}
        atomic_json(self.partial / 'COMPLETE.json', result)
        atomic_json(self.partial / 'progress.json', result)
        sync_filesystem(self.partial)
        if self.final.exists():
            raise RuntimeError('Final destination exists; refusing overwrite')
        os.rename(self.partial, self.final)
        sync_filesystem(DESTINATION)
        print(json.dumps({'passed': True, 'snapshot': str(self.final), 'verification': verified}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'\d{8}T\d{6}Z', args.run):
        parser.error('Use a UTC run ID: YYYYMMDDTHHMMSSZ')
    os.umask(0o077)
    with open('/run/lock/homelab-plaintext-bulk.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        snapshot = Snapshot(args.run)
        def interrupted(signum, frame):
            raise SystemExit('Interrupted; snapshot remains incomplete')
        for sig in [signal.SIGTERM, signal.SIGHUP]:
            signal.signal(sig, interrupted)
        try:
            snapshot.execute(args.resume)
        except BaseException as error:
            if snapshot.partial.is_dir() and not snapshot.partial.is_symlink():
                snapshot.progress('failed', error=str(error))
            raise


if __name__ == '__main__':
    main()
