#!/usr/bin/env python3
"""Read-only 2025 backup audit. All writes are confined to a new report directory."""
import argparse
import concurrent.futures
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import threading
import time

BACKUP = Path('/mnt/backup')
OLD_NAMES = ('backup-20250825-230743', 'backup-20250826-060646')
REFERENCE = BACKUP / 'homelab-bulk/20261207T160553Z'
REPORTS = BACKUP / 'homelab-backup-reports'
BACKUP_UUID = '0a9b9252-ee36-4fd4-94f9-72c2de8e49e8'


def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def signature(s):
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns,
            s.st_mode, s.st_uid, s.st_gid]


def file_metadata(fd):
    s = os.fstat(fd)
    return {'type': 'file', 'size': s.st_size, 'mode': stat.S_IMODE(s.st_mode),
            'uid': s.st_uid, 'gid': s.st_gid, 'mtime_ns': s.st_mtime_ns,
            'xattrs': {n: hashlib.sha256(os.getxattr(fd, n)).hexdigest()
                       for n in sorted(os.listxattr(fd))}}


@contextlib.contextmanager
def open_beneath(root, relative):
    """Open every path component without following symlinks, including ancestors."""
    parts = PurePosixPath(relative).parts
    if not parts or relative.startswith('/') or '..' in parts or '.' in parts:
        raise ValueError('Unsafe relative path')
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NOATIME', 0)
    parent = os.open(root, flags | os.O_DIRECTORY)
    fd = None
    try:
        device = os.fstat(parent).st_dev
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            if os.fstat(child).st_dev != device:
                os.close(child)
                raise RuntimeError('Nested filesystem refused')
            os.close(parent)
            parent = child
        fd = os.open(parts[-1], flags, dir_fd=parent)
        if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_dev != device:
            raise RuntimeError('Only regular files on the same filesystem are allowed')
        yield fd, parent, parts[-1]
    finally:
        if fd is not None:
            os.close(fd)
        os.close(parent)


def inspect_file(root, relative, expected=None, hash_contents=False, counter=None):
    with open_beneath(root, relative) as (fd, parent, name):
        before = signature(os.fstat(fd))
        if expected is not None and before != expected:
            raise RuntimeError('File changed since inventory')
        metadata = file_metadata(fd)
        digest = None
        if hash_contents:
            h = hashlib.sha256()
            if hasattr(os, 'posix_fadvise'):
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_SEQUENTIAL)
            while True:
                block = os.read(fd, 8 * 2**20)
                if not block:
                    break
                h.update(block)
                if counter:
                    counter(len(block))
            digest = h.hexdigest()
        if (before != signature(os.fstat(fd)) or
                before != signature(os.stat(name, dir_fd=parent, follow_symlinks=False))):
            raise RuntimeError('File changed while reading')
        return {'signature': before, 'metadata': metadata, 'sha256': digest}


def atomic_json(path, value):
    temporary = path.with_suffix('.tmp')
    with temporary.open('w') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


class Audit:
    def __init__(self, run):
        self.run = run
        self.output = REPORTS / ('2025-audit-' + run)
        self.state = {'run': run, 'started_utc': utc(), 'reference': str(REFERENCE),
                      'roots': [str(BACKUP / n) for n in OLD_NAMES]}
        self.bytes_read = 0
        self.counter_lock = threading.Lock()
        self.db = None

    def progress(self, phase, **values):
        self.state.update(phase=phase, updated_utc=utc(), bytes_read=self.bytes_read, **values)
        atomic_json(self.output / 'progress.json', self.state)
        print(json.dumps({k: v for k, v in self.state.items() if k not in ['roots']}), flush=True)

    def issue(self, path, stage, reason):
        # JSON keeps unusual filenames and diagnostics separate from CSV authoring.
        self.db.execute('INSERT INTO issues VALUES (?,?,?)',
                        (str(path).encode('utf-8', 'backslashreplace').decode(), stage, str(reason)))

    def add_bytes(self, amount):
        with self.counter_lock:
            self.bytes_read += amount

    def preflight(self, resume):
        if os.geteuid() != 0 or not os.path.ismount(BACKUP):
            raise RuntimeError('Run as root with Backup mounted')
        uuid = subprocess.check_output(['findmnt', '-rn', '-o', 'UUID', '--target', str(BACKUP)], text=True).strip()
        if uuid != BACKUP_UUID:
            raise RuntimeError('Backup filesystem UUID mismatch')
        if shutil.disk_usage(BACKUP).free < 10 * 2**30:
            raise RuntimeError('Insufficient report space')
        self.device = BACKUP.stat().st_dev
        for path in [REPORTS, REFERENCE, REFERENCE / 'data', *(BACKUP / n for n in OLD_NAMES)]:
            if path.is_symlink() or path.resolve() != path or path.stat().st_dev != self.device or not path.is_dir():
                raise RuntimeError('Unsafe audit root: ' + str(path))
        if (self.output / 'COMPLETE.json').exists():
            raise RuntimeError('Completed audit already exists')
        if self.output.exists():
            if not resume or self.output.is_symlink() or self.output.resolve() != self.output:
                raise RuntimeError('Report directory exists; explicit resume required')
            old = json.loads((self.output / 'progress.json').read_text())
            if old['reference'] != self.state['reference'] or old['roots'] != self.state['roots']:
                raise RuntimeError('Resume scope differs')
            self.state['started_utc'] = old['started_utc']
            self.state['previous_reference_manifest_sha256'] = old.get('reference_manifest_sha256')
        else:
            if resume:
                raise RuntimeError('No existing audit to resume')
            self.output.mkdir(mode=0o700)
            shutil.copy2(__file__, self.output / 'audit-tool.py')
        self.db = sqlite3.connect(self.output / 'audit.sqlite')
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA cache_size=-65536')
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS reference(path TEXT PRIMARY KEY,size INTEGER,sha256 TEXT,metadata TEXT);
          CREATE INDEX IF NOT EXISTS reference_hash ON reference(size,sha256,path);
          CREATE TABLE IF NOT EXISTS entries(path TEXT PRIMARY KEY,root TEXT,relative TEXT,kind TEXT,dev INTEGER,inode INTEGER,size INTEGER,signature TEXT,metadata TEXT);
          CREATE INDEX IF NOT EXISTS entries_inode ON entries(dev,inode);
          CREATE TABLE IF NOT EXISTS final_entries(path TEXT PRIMARY KEY,root TEXT,relative TEXT,kind TEXT,dev INTEGER,inode INTEGER,size INTEGER,signature TEXT,metadata TEXT);
          CREATE TABLE IF NOT EXISTS inodes(dev INTEGER,inode INTEGER,size INTEGER,signature TEXT,sha256 TEXT,status TEXT,PRIMARY KEY(dev,inode));
          CREATE TABLE IF NOT EXISTS verified_reference(size INTEGER,sha256 TEXT,path TEXT,signature TEXT,metadata TEXT,PRIMARY KEY(size,sha256));
          CREATE TABLE IF NOT EXISTS issues(path TEXT,stage TEXT,reason TEXT);
        ''')
        self.db.execute('DELETE FROM issues')
        self.progress('validating-reference')

    def load_reference(self):
        completion = json.loads((REFERENCE / 'COMPLETE.json').read_text())
        if completion.get('passed') is not True or completion.get('phase') != 'complete':
            raise RuntimeError('Reference snapshot is not complete and verified')
        expected = completion['verification']
        self.db.execute('DELETE FROM reference')
        h = hashlib.sha256()
        counts = {'files': 0, 'bytes': 0, 'entries': 0}
        with open_beneath(REFERENCE, 'file-manifest.jsonl') as (fd, parent, name):
            before = signature(os.fstat(fd))
            with os.fdopen(os.dup(fd), 'rb') as stream:
                for line in stream:
                    h.update(line)
                    row = json.loads(line)
                    counts['entries'] += 1
                    relative = row['path']
                    parts = PurePosixPath(relative).parts
                    if not parts or parts[0] not in ['files', 'audiobooks', 'ebooks'] or relative.startswith('/') or '..' in parts:
                        raise RuntimeError('Unsafe reference manifest path')
                    if row['type'] == 'file':
                        digest = row.pop('sha256')
                        if not re.fullmatch('[a-f0-9]{64}', digest):
                            raise RuntimeError('Invalid reference file hash')
                        counts['files'] += 1
                        counts['bytes'] += row['size']
                        row.pop('path')
                        self.db.execute('INSERT INTO reference VALUES (?,?,?,?)',
                                        (relative, row['size'], digest, json.dumps(row)))
            if before != signature(os.fstat(fd)):
                raise RuntimeError('Reference manifest changed while reading')
        if h.hexdigest() != expected['manifest_sha256'] or any(counts[k] != expected[k] for k in counts):
            raise RuntimeError('Reference manifest checksum or counts do not match')
        previous = self.state.get('previous_reference_manifest_sha256')
        if previous and previous != h.hexdigest():
            raise RuntimeError('Reference baseline differs from the original audit')
        self.reference_manifest = h.hexdigest()
        self.db.commit()
        self.progress('reference-validated', reference_counts=counts, reference_manifest_sha256=h.hexdigest())

    def inventory(self, final=False):
        table = 'final_entries' if final else 'entries'
        self.db.execute('DELETE FROM ' + table)
        count = 0
        for root_name in OLD_NAMES:
            root = BACKUP / root_name
            def error(error):
                self.issue(error.filename or root, 'inventory', error)
            for parent, dirs, files, parent_fd in os.fwalk(root, follow_symlinks=False, onerror=error):
                parent_stat = os.fstat(parent_fd)
                if parent_stat.st_dev != self.device:
                    raise RuntimeError('Nested filesystem refused')
                entries = [('.', parent_stat)]
                for name in list(dirs):
                    s = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
                    if not stat.S_ISDIR(s.st_mode) or s.st_dev != self.device:
                        dirs.remove(name)
                        entries.append((name, s))
                for name in files:
                    try:
                        entries.append((name, os.stat(name, dir_fd=parent_fd, follow_symlinks=False)))
                    except OSError as e:
                        self.issue(Path(parent) / name, 'inventory', e)
                for name, s in entries:
                    path = Path(parent) if name == '.' else Path(parent) / name
                    try:
                        str(path).encode('utf-8')
                        relative = str(path.relative_to(root))
                        kind = 'file' if stat.S_ISREG(s.st_mode) else 'directory' if stat.S_ISDIR(s.st_mode) else 'symlink' if stat.S_ISLNK(s.st_mode) else 'special'
                        metadata = {}
                        if s.st_dev != self.device:
                            kind = 'nested_filesystem'
                            self.issue(path, 'inventory', 'Nested filesystem was not traversed')
                        elif kind == 'file':
                            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NOATIME', 0), dir_fd=parent_fd)
                            try:
                                if signature(s) != signature(os.fstat(fd)):
                                    raise RuntimeError('File changed during inventory')
                                metadata = file_metadata(fd)
                                if signature(s) != signature(os.fstat(fd)):
                                    raise RuntimeError('File metadata changed during inventory')
                            finally:
                                os.close(fd)
                        elif kind == 'symlink':
                            metadata = {'target': os.readlink(name, dir_fd=parent_fd)}
                        self.db.execute('INSERT INTO ' + table + ' VALUES (?,?,?,?,?,?,?,?,?)',
                                        (str(path), root_name, relative, kind, s.st_dev, s.st_ino,
                                         s.st_size if kind == 'file' else 0, json.dumps(signature(s)), json.dumps(metadata)))
                        count += 1
                        if count % 5000 == 0:
                            self.db.commit()
                            self.progress('final-inventory' if final else 'inventory', inventory_entries=count)
                    except (OSError, RuntimeError, UnicodeError) as e:
                        self.issue(path, 'inventory', e)
            self.db.commit()
        self.progress('final-inventory-finished' if final else 'inventory-finished', inventory_entries=count)

    def process_pool(self, jobs, worker, consume, phase):
        total = len(jobs)
        done = 0
        iterator = iter(jobs)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            pending = {}
            for _ in range(min(8, total)):
                job = next(iterator)
                pending[pool.submit(worker, job)] = job
            while pending:
                ready, _ = concurrent.futures.wait(pending, timeout=15, return_when=concurrent.futures.FIRST_COMPLETED)
                for future in ready:
                    job = pending.pop(future)
                    try:
                        consume(job, future.result(), None)
                    except Exception as e:
                        consume(job, None, e)
                    done += 1
                    try:
                        next_job = next(iterator)
                        pending[pool.submit(worker, next_job)] = next_job
                    except StopIteration:
                        pass
                if not ready or done % 100 == 0 or not pending:
                    self.db.commit()
                    self.progress(phase, phase_files_done=done, phase_files_total=total)
        self.db.commit()

    def hash_old(self):
        sizes = {r[0] for r in self.db.execute('SELECT DISTINCT size FROM reference')}
        rows = self.db.execute("SELECT root,relative,dev,inode,size,signature FROM entries WHERE kind='file' GROUP BY dev,inode ORDER BY path").fetchall()
        jobs = []
        for row in rows:
            root, relative, dev, inode, size, sig = row
            cache = self.db.execute('SELECT signature,status FROM inodes WHERE dev=? AND inode=?', (dev, inode)).fetchone()
            if cache and cache[0] == sig and cache[1] in ['hashed', 'unmatched_size']:
                continue
            if size not in sizes:
                self.db.execute('INSERT OR REPLACE INTO inodes VALUES (?,?,?,?,?,?)', (dev, inode, size, sig, None, 'unmatched_size'))
            else:
                jobs.append(row)
        self.progress('hashing-2025', unique_2025_inodes=len(rows), candidate_inodes_to_hash=len(jobs),
                      candidate_bytes_to_hash=sum(j[4] for j in jobs))
        def worker(row):
            root, relative, dev, inode, size, sig = row
            return inspect_file(BACKUP / root, relative, json.loads(sig), True, self.add_bytes)
        def consume(row, result, error):
            root, relative, dev, inode, size, sig = row
            if error:
                self.issue(BACKUP / root / relative, 'hashing-2025', error)
            self.db.execute('INSERT OR REPLACE INTO inodes VALUES (?,?,?,?,?,?)',
                            (dev, inode, size, sig, result['sha256'] if result else None, 'error' if error else 'hashed'))
        self.process_pool(jobs, worker, consume, 'hashing-2025')

    def verify_references(self):
        groups = self.db.execute("SELECT DISTINCT i.size,i.sha256 FROM inodes i WHERE i.status='hashed' AND EXISTS (SELECT 1 FROM reference r WHERE r.size=i.size AND r.sha256=i.sha256) ORDER BY i.size DESC").fetchall()
        jobs = []
        for size, sha in groups:
            cache = self.db.execute('SELECT path,signature FROM verified_reference WHERE size=? AND sha256=?', (size, sha)).fetchone()
            if cache:
                try:
                    current = inspect_file(REFERENCE / 'data', cache[0])
                    if current['signature'] == json.loads(cache[1]):
                        continue
                except (OSError, RuntimeError):
                    pass
                self.db.execute('DELETE FROM verified_reference WHERE size=? AND sha256=?', (size, sha))
            paths = self.db.execute('SELECT path FROM reference WHERE size=? AND sha256=? ORDER BY path', (size, sha)).fetchall()
            jobs.append((size, sha, [p[0] for p in paths]))
        self.progress('verifying-matching-reference-files', reference_groups=len(groups), reference_groups_to_hash=len(jobs),
                      reference_bytes_to_hash=sum(j[0] for j in jobs))
        def worker(row):
            size, sha, paths = row
            errors = []
            for path in paths:
                try:
                    result = inspect_file(REFERENCE / 'data', path, hash_contents=True, counter=self.add_bytes)
                    if result['metadata']['size'] != size or result['sha256'] != sha:
                        raise RuntimeError('Current reference contents differ from verified manifest')
                    return path, result, errors
                except (OSError, RuntimeError) as e:
                    errors.append((str(REFERENCE / 'data' / path), str(e)))
            return None, None, errors
        def consume(row, value, error):
            size, sha, paths = row
            if error:
                self.issue(REFERENCE / 'data' / paths[0], 'reference-hash', error)
                return
            path, result, errors = value
            for path_error, reason in errors:
                self.issue(path_error, 'reference-hash', reason)
            if result:
                self.db.execute('INSERT OR REPLACE INTO verified_reference VALUES (?,?,?,?,?)',
                                (size, sha, path, json.dumps(result['signature']), json.dumps(result['metadata'])))
        self.process_pool(jobs, worker, consume, 'verifying-matching-reference-files')

    def finish(self):
        self.inventory(final=True)
        changes = self.db.execute('''SELECT COUNT(*) FROM entries e LEFT JOIN final_entries f USING(path)
          WHERE f.path IS NULL OR e.signature<>f.signature OR e.metadata<>f.metadata OR e.kind<>f.kind''').fetchone()[0]
        additions = self.db.execute('SELECT COUNT(*) FROM final_entries f LEFT JOIN entries e USING(path) WHERE e.path IS NULL').fetchone()[0]
        if changes or additions:
            raise RuntimeError(f'2025 backup tree changed during audit: {changes} changed/removed, {additions} added; resume to recheck')
        for size, sha, path, sig, metadata in self.db.execute('SELECT * FROM verified_reference'):
            current = inspect_file(REFERENCE / 'data', path)
            if current['signature'] != json.loads(sig) or current['metadata'] != json.loads(metadata):
                raise RuntimeError('A matching reference file changed after hashing; resume to recheck')
        if inspect_file(REFERENCE, 'file-manifest.jsonl', hash_contents=True)['sha256'] != self.reference_manifest:
            raise RuntimeError('Reference manifest changed')
        self.progress('writing-results')
        self.db.commit()
        query = '''SELECT e.path,e.root,e.size,e.metadata,i.sha256,v.path,v.metadata
          FROM entries e JOIN inodes i ON e.dev=i.dev AND e.inode=i.inode
          JOIN verified_reference v ON i.size=v.size AND i.sha256=v.sha256
          WHERE e.kind='file' AND i.status='hashed' ORDER BY e.path'''
        matched = 0
        exact_metadata = 0
        matched_bytes = 0
        counts_by_root = {}
        h = hashlib.sha256()
        with (self.output / 'matches.jsonl').open('wb') as stream:
            for path, root, size, old_meta, sha, reference, new_meta in self.db.execute(query):
                a, b = json.loads(old_meta), json.loads(new_meta)
                differences = {k: {'backup': a.get(k), 'snapshot': b.get(k)} for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}
                row = {'backup_path': path, 'matching_snapshot_path': str(REFERENCE / 'data' / reference),
                       'size_bytes': size, 'sha256': sha, 'contents_identical': True,
                       'metadata_identical': not differences, 'metadata_differences': json.dumps(differences, separators=(',', ':'))}
                line = (json.dumps(row) + '\n').encode()
                stream.write(line)
                h.update(line)
                matched += 1
                exact_metadata += not differences
                matched_bytes += size
                item = counts_by_root.setdefault(root, {'matched_paths': 0, 'matched_logical_bytes': 0})
                item['matched_paths'] += 1
                item['matched_logical_bytes'] += size
            stream.flush()
            os.fsync(stream.fileno())
        kinds = dict(self.db.execute('SELECT kind,COUNT(*) FROM entries GROUP BY kind').fetchall())
        unresolved = self.db.execute('''SELECT COUNT(*) FROM entries e
          LEFT JOIN inodes i ON e.dev=i.dev AND e.inode=i.inode
          WHERE e.kind='file' AND (i.status IS NULL OR i.status='error' OR
          (i.status='hashed' AND EXISTS(SELECT 1 FROM reference r WHERE r.size=i.size AND r.sha256=i.sha256)
          AND NOT EXISTS(SELECT 1 FROM verified_reference v WHERE v.size=i.size AND v.sha256=i.sha256)))''').fetchone()[0]
        issue_count = self.db.execute('SELECT COUNT(*) FROM issues').fetchone()[0]
        with (self.output / 'issues.jsonl').open('w') as stream:
            for path, stage, reason in self.db.execute('SELECT * FROM issues ORDER BY path'):
                stream.write(json.dumps({'path': path, 'stage': stage, 'reason': reason}) + '\n')
        inode_stats = self.db.execute("SELECT COUNT(*),SUM(size) FROM (SELECT dev,inode,size FROM entries WHERE kind='file' GROUP BY dev,inode)").fetchone()
        matched_inode_stats = self.db.execute('''SELECT COUNT(*),SUM(size) FROM (
          SELECT e.dev,e.inode,e.size FROM entries e JOIN inodes i ON e.dev=i.dev AND e.inode=i.inode
          JOIN verified_reference v ON i.size=v.size AND i.sha256=v.sha256
          WHERE e.kind='file' AND i.status='hashed' GROUP BY e.dev,e.inode)''').fetchone()
        summary = {**self.state, 'phase': 'complete', 'completed_utc': utc(),
                   'passed': issue_count == 0 and unresolved == 0, 'issues': issue_count,
                   'inventory': kinds, 'regular_file_paths': kinds.get('file', 0),
                   'unique_2025_inodes': inode_stats[0], 'unique_2025_inode_bytes': inode_stats[1],
                   'matched_paths': matched, 'matched_logical_bytes_by_path': matched_bytes,
                   'matched_unique_inodes': matched_inode_stats[0], 'matched_unique_inode_bytes': matched_inode_stats[1] or 0,
                   'metadata_identical_paths': exact_metadata,
                   'unmatched_paths': kinds.get('file', 0) - matched - unresolved,
                   'unresolved_paths': unresolved, 'by_root': counts_by_root,
                   'reference_contents_reread': True, 'source_inventory_unchanged': True,
                   'matches_jsonl_sha256': h.hexdigest(), 'backup_data_modified': False,
                   'notes': ['Matched logical bytes count every path, including hard links across the two snapshots.',
                             'Unmatched means no verified standalone-file match in the latest snapshot; archive members were not unpacked.',
                             'Symlinks and special files are inventoried but never followed or read as regular-file contents.']}
        atomic_json(self.output / 'COMPLETE.json', summary)
        atomic_json(self.output / 'progress.json', summary)
        print('AUDIT_COMPLETE ' + json.dumps(summary), flush=True)

    def execute(self, resume):
        self.preflight(resume)
        self.load_reference()
        self.inventory()
        self.hash_old()
        self.verify_references()
        self.finish()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'\d{8}T\d{6}Z', args.run):
        parser.error('Run ID must use UTC YYYYMMDDTHHMMSSZ')
    os.umask(0o077)
    with open('/run/lock/homelab-2025-audit.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        audit = Audit(args.run)
        def interrupted(signum, frame):
            raise SystemExit('Audit interrupted; use explicit resume')
        for sig in [signal.SIGTERM, signal.SIGHUP]:
            signal.signal(sig, interrupted)
        try:
            audit.execute(args.resume)
        except BaseException as e:
            if audit.db is not None:
                audit.db.commit()
                audit.progress('failed', error=str(e))
            raise
        finally:
            if audit.db is not None:
                audit.db.close()


if __name__ == '__main__':
    main()
