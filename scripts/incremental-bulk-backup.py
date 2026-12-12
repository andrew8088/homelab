#!/usr/bin/env python3
"""Verified plaintext snapshots, reusing only proven unchanged file groups."""
import argparse
import collections
import datetime
import fcntl
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import subprocess
import time

import backup_fs as fs

SOURCE = Path('/mnt/primary/k3s-storage')
DESTINATION = Path('/mnt/backup/homelab-bulk')
STATE = Path('/mnt/backup/homelab-backup-state')
NAMES = ('files', 'audiobooks', 'ebooks')
UUIDS = {'/mnt/primary': 'd086f758-5c91-41d4-84a6-0aa7d89a411d',
         '/mnt/backup': '0a9b9252-ee36-4fd4-94f9-72c2de8e49e8',
         '/mnt/vault': 'c74c20bf-0406-4e09-9280-443c249aae6b'}
RESERVE = 200 * 2**30


def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def scoped(value):
    fs.relative(value)
    fs.require(PurePosixPath(value).parts[0] in NAMES, 'Path is outside the approved bulk scope')
    return value


def load_snapshot(path):
    fs.require(path.is_dir() and not path.is_symlink() and path.resolve() == path, 'Unsafe completed snapshot')
    complete = json.loads((path / 'COMPLETE.json').read_text())
    fs.require(complete.get('passed') is True and complete.get('phase') == 'complete', 'Snapshot is not verified')
    fs.require(fs.digest_file(path / 'file-manifest.jsonl') == complete['verification']['manifest_sha256'], 'Manifest checksum mismatch')
    manifest = {}
    with (path / 'file-manifest.jsonl').open() as stream:
        for line in stream:
            row = json.loads(line)
            name = scoped(row.pop('path'))
            sha = row.pop('sha256')
            fs.require(name not in manifest, 'Duplicate manifest path')
            if row['type'] == 'file':
                fs.require(re.fullmatch('[a-f0-9]{64}', sha), 'Invalid content hash')
            manifest[name] = {'metadata': row, 'sha256': sha}
    counts = {'entries': len(manifest), 'files': sum(r['metadata']['type'] == 'file' for r in manifest.values()),
              'bytes': sum(r['metadata'].get('size', 0) for r in manifest.values())}
    fs.require(all(counts[k] == complete['verification'][k] for k in counts), 'Manifest totals mismatch')
    proofs = {}
    cache = path / 'verified.sqlite'
    fs.require(cache.is_file() and not cache.is_symlink(), 'Snapshot verification proof cache is missing')
    with sqlite3.connect(cache.as_uri() + '?mode=ro', uri=True) as db:
        fs.require(db.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'Verification proof cache is corrupt')
        for name, source, destination, metadata, sha in db.execute('SELECT * FROM verified'):
            if name in manifest and manifest[name]['metadata']['type'] == 'file':
                md = json.loads(metadata)
                fs.require(md == manifest[name]['metadata'] and sha == manifest[name]['sha256'], 'Verification proof differs from manifest')
                proofs[name] = {'source': json.loads(source), 'destination': json.loads(destination), 'metadata': md, 'sha256': sha}
    fs.require(len(proofs) == counts['files'], 'Some file verification proofs are missing')
    return {'path': path, 'complete': complete, 'manifest': manifest, 'proofs': proofs}


def latest_snapshot(destination):
    candidates = sorted((p for p in destination.iterdir() if re.fullmatch(r'\d{8}T\d{6}Z', p.name)), reverse=True)
    return load_snapshot(candidates[0]) if candidates else None


class Snapshot:
    def __init__(self, run, source=SOURCE, destination=DESTINATION, state=STATE, previous=None,
                 trusted_source=None, source_integrity=None, reserve=RESERVE, reuse_incomplete=None):
        fs.require(re.fullmatch(r'\d{8}T\d{6}Z', run), 'Invalid run identifier')
        self.run, self.source, self.destination, self.state_root = run, source, destination, state
        self.previous, self.trusted_source = previous, trusted_source
        self.source_integrity = source_integrity
        self.reserve = reserve
        self.reuse_incomplete = reuse_incomplete
        self.partial = destination / ('.incomplete-' + run)
        self.final = destination / run
        self.data = self.partial / 'data'
        self.state = {'run': run, 'plaintext': True, 'started_utc': utc(), 'phase': 'starting',
                      'sources': [str(source / name) for name in NAMES], 'destination': str(self.final),
                      'copied_bytes': 0, 'linked_files': 0, 'copied_files': 0,
                      'previous_snapshot': str(previous['path']) if previous else None}
        self.last_progress = 0
        self.copy_hashes = {}
        self.target_groups = {}
        self.baseline_used = {}
        self.created_partial = False

    def progress(self, phase, **values):
        self.state.update(phase=phase, updated_utc=utc(), **values)
        fs.atomic_json(self.partial / 'progress.json', self.state)
        print(json.dumps(self.state), flush=True)
        self.last_progress = time.monotonic()

    def check_space(self, required=0):
        if hasattr(self, 'devices'):
            fs.require(all(path.stat().st_dev == device and path.resolve() == path and not path.is_symlink()
                           for path, device in self.devices.items()), 'A backup filesystem or root changed during the run')
        fs.require(shutil.disk_usage(self.destination).free >= self.reserve + required, 'Insufficient space with 200 GiB reserve')

    def initialize(self):
        fs.require(not self.final.exists() and not self.partial.exists(), 'Run path already exists; refuse overwrite')
        for root in [self.source, self.destination, self.state_root]:
            fs.require(root.is_dir() and not root.is_symlink() and root.resolve() == root, 'Unsafe root')
        self.devices = {root: root.stat().st_dev for root in [self.source, self.destination, self.state_root]}
        self.partial.mkdir(mode=0o700)
        self.created_partial = True
        self.data.mkdir(mode=0o700)
        self.integrity = fs.Integrity(self.state_root / 'integrity.sqlite')
        self.progress('inventory')
        self.initial = fs.scan(self.source, NAMES)
        if self.trusted_source:
            source_manifest = self.trusted_source['manifest']
            fs.require(set(source_manifest) == set(self.initial), 'Trusted source path set differs')
            fs.require(all(row['metadata'] == source_manifest[p]['metadata'] for p, row in self.initial.items()), 'Trusted source metadata differs')
        self.incomplete_inventory = {}
        if self.reuse_incomplete is not None:
            self.inventory_incomplete()
        groups = collections.defaultdict(list)
        for path, row in self.initial.items():
            if row['metadata']['type'] == 'file':
                groups[tuple(row['signature'][:2])].append(path)
        self.groups = list(groups.values())
        # A verified hard-link group has one content hash and one backup inode.
        previous_by_inode = {}
        if self.previous:
            for name, proof in self.previous['proofs'].items():
                previous_by_inode.setdefault(tuple(proof['source'][:2]), name)
        self.group_plan = []
        used_previous_inodes = {}
        allocated = 0
        reused_bytes = 0
        rehashed_bytes = 0
        for index, paths in enumerate(self.groups):
            first = paths[0]
            row = self.initial[first]
            candidate = None
            source_hash = None
            for name in paths:
                entry = self.incomplete_inventory.get(name)
                if entry and entry['metadata'] == row['metadata']:
                    inode = tuple(entry['signature'][:2])
                    if inode not in used_previous_inodes:
                        used_previous_inodes[inode] = index
                        candidate = name
                        break
            if self.previous:
                old_name = previous_by_inode.get(tuple(row['signature'][:2]))
                rename_candidate = old_name if old_name not in paths else None
                candidates = [*paths, rename_candidate] if rename_candidate else paths
                for name in candidates:
                    previous = self.previous['manifest'].get(name)
                    proof = self.previous['proofs'].get(name)
                    if not previous or not proof or previous['metadata'] != row['metadata']:
                        continue
                    moved = name == rename_candidate
                    trusted_equal = self.trusted_source and self.trusted_source['manifest'][first]['sha256'] == previous['sha256']
                    source_equal = proof['source'] == row['signature'][:5]
                    if moved or not (trusted_equal or source_equal):
                        if (self.trusted_source and not trusted_equal) or proof['source'][:4] != row['signature'][:4]:
                            continue
                        # Renames and ctime-only changes need one stable read per source inode.
                        if source_hash is None:
                            with fs.regular(self.source, first) as (fd, parent, leaf):
                                sig, _ = self.check_source(first, fd, parent, leaf)
                                source_hash = fs.digest_fd(fd, sig)
                                self.check_source(first, fd, parent, leaf)
                            rehashed_bytes += row['metadata']['size']
                            if time.monotonic() - self.last_progress > 30:
                                self.progress('checking-source-hashes', source_bytes_hashed=rehashed_bytes)
                        if source_hash != previous['sha256']:
                            continue
                    with fs.regular(self.previous['path'] / 'data', name) as (fd, parent, leaf):
                        sig, md = fs.inspect(fd, parent, leaf)
                        fs.require(md == previous['metadata'], 'Previous snapshot metadata changed')
                        old_inode = tuple(sig[:2])
                        if old_inode in used_previous_inodes and used_previous_inodes[old_inode] != index:
                            continue  # Preserve distinct source inode groups.
                        candidate = name
                        used_previous_inodes[old_inode] = index
                        break
            if candidate is None:
                allocated += row['allocated']
            else:
                reused_bytes += row['metadata']['size']
            self.group_plan.append((paths, candidate))
        # New directories, the inode registry, manifest and proof database also
        # consume space when nearly every data file is hard-linked.
        overhead = 2 * 2**30 + len(self.initial) * 16384
        self.progress('capacity-plan', source_bytes_hashed=rehashed_bytes, reuse_bytes=reused_bytes,
                      copy_allocated_bytes=allocated, estimated_overhead_bytes=overhead,
                      projected_free_bytes=shutil.disk_usage(self.destination).free - allocated - overhead,
                      reserve_bytes=self.reserve)
        self.check_space(allocated + overhead)
        fs.atomic_json(self.partial / 'copy-plan.json', {'group_count': len(self.groups),
                       'groups_to_copy': sum(c is None for _, c in self.group_plan),
                       'estimated_new_allocated_bytes': allocated, 'reserve_bytes': self.reserve})
        for path, row in sorted(self.initial.items(), key=lambda item: len(PurePosixPath(item[0]).parts)):
            if row['metadata']['type'] == 'directory':
                with fs.directory(self.data, str(PurePosixPath(path).parent)) as parent:
                    os.mkdir(PurePosixPath(path).name, 0o700, dir_fd=parent)
        self.integrity.commit()

    def inventory_incomplete(self):
        run = self.reuse_incomplete
        fs.require(re.fullmatch(r'\d{8}T\d{6}Z', run) and run != self.run,
                   'A distinct incomplete run identifier is required')
        fs.require(self.trusted_source and self.previous is None, 'Incomplete reuse is only for the first Vault seed')
        root = self.destination / ('.incomplete-' + run)
        data = root / 'data'
        progress = root / 'progress.json'
        fs.require(root.resolve() == root and data.resolve() == data and root.is_dir() and data.is_dir()
                   and data.stat().st_dev == self.destination.stat().st_dev,
                   'Unsafe incomplete Vault tree')
        fs.require(not (root / 'COMPLETE.json').exists() and progress.is_file() and not progress.is_symlink(),
                   'Expected an unpublished Vault seed with progress')
        proof = json.loads(progress.read_bytes())
        fs.require(proof.get('run') == run and proof.get('phase') == 'failed' and proof.get('plaintext') is True
                   and proof.get('destination') == str(self.destination / run)
                   and proof.get('sources') == self.state['sources'], 'Failed Vault seed came from a different source')
        self.incomplete_data = data
        self.incomplete_inventory = fs.scan(data, NAMES)
        self.state.update(reused_incomplete_run=run, reused_incomplete_files=0, reused_incomplete_bytes=0)

    def check_source(self, path, fd, parent, leaf):
        sig, md = fs.inspect(fd, parent, leaf)
        if sig != self.initial[path]['signature'] or md != self.initial[path]['metadata']:
            raise fs.Changed('Source file changed since inventory')
        return sig, md

    def source_certificate(self, path, fd, parent, leaf):
        sig, md = self.check_source(path, fd, parent, leaf)
        if self.trusted_source:
            proof = self.trusted_source['proofs'][path]
            sha = self.trusted_source['manifest'][path]['sha256']
            fs.require(self.source_integrity is not None, 'Trusted source integrity registry is required')
            self.source_integrity.certify(fd, parent, leaf, md, sha, proof)
        return sig, md

    def link_previous(self, paths, candidate):
        previous = self.previous
        expected = previous['manifest'][candidate]
        first = paths[0]
        with fs.regular(self.source, first) as (source_fd, source_parent, source_name):
            self.source_certificate(first, source_fd, source_parent, source_name)
            with fs.regular(previous['path'] / 'data', candidate) as (old_fd, old_parent, old_name):
                before, readback = self.integrity.certify(old_fd, old_parent, old_name, expected['metadata'], expected['sha256'], previous['proofs'][candidate])
                with fs.directory(self.data, str(PurePosixPath(first).parent)) as parent:
                    os.link(old_name, PurePosixPath(first).name, src_dir_fd=old_parent, dst_dir_fd=parent, follow_symlinks=False)
                self.integrity.controlled(old_fd, before, expected['metadata'], expected['sha256'])
                for name in paths[1:]:
                    before = fs.signature(os.fstat(old_fd))
                    self.link_current(first, name)
                    self.integrity.controlled(old_fd, before, expected['metadata'], expected['sha256'])
                self.target_groups[first] = {'paths': paths, 'sha256': expected['sha256'], 'readback': False}
                self.baseline_used[candidate] = expected
                self.state['linked_files'] += len(paths)
            self.check_source(first, source_fd, source_parent, source_name)

    def link_current(self, first, name):
        with fs.directory(self.data, str(PurePosixPath(first).parent)) as source_parent:
            with fs.directory(self.data, str(PurePosixPath(name).parent)) as target_parent:
                os.link(PurePosixPath(first).name, PurePosixPath(name).name,
                        src_dir_fd=source_parent, dst_dir_fd=target_parent, follow_symlinks=False)

    def link_incomplete(self, paths, candidate):
        first = paths[0]
        entry = self.incomplete_inventory[candidate]
        path = PurePosixPath(first)
        with fs.regular(self.incomplete_data, candidate) as (fd, old_parent, leaf):
            sig, md = fs.inspect(fd, old_parent, leaf)
            fs.require(sig == entry['signature'] and md == entry['metadata'], 'Incomplete Vault file changed')
            with fs.directory(self.data, str(path.parent)) as parent:
                os.link(leaf, path.name, src_dir_fd=old_parent, dst_dir_fd=parent, follow_symlinks=False)
                linked = fs.signature(os.stat(path.name, dir_fd=parent, follow_symlinks=False))
                fs.require(linked == fs.signature(os.fstat(fd)), 'Incomplete Vault link changed identity')
        for name in paths[1:]:
            self.link_current(first, name)
        self.target_groups[first] = {'paths': paths, 'sha256': self.trusted_source['manifest'][first]['sha256'],
                                     'readback': True}
        self.state['reused_incomplete_files'] += len(paths)
        self.state['reused_incomplete_bytes'] += md['size']

    def copy_group(self, paths):
        first = paths[0]
        expected = self.initial[first]
        import hashlib
        h = hashlib.sha256()
        with fs.regular(self.source, first) as (source_fd, source_parent, source_name):
            self.check_source(first, source_fd, source_parent, source_name)
            with fs.directory(self.data, str(PurePosixPath(first).parent)) as parent:
                fd = os.open(PurePosixPath(first).name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                try:
                    while True:
                        block = os.read(source_fd, 8 * 2**20)
                        if not block:
                            break
                        h.update(block)
                        if not any(block):
                            os.lseek(fd, len(block), os.SEEK_CUR)
                        else:
                            view = memoryview(block)
                            while view:
                                view = view[os.write(fd, view):]
                        self.state['copied_bytes'] += len(block)
                        if time.monotonic() - self.last_progress > 15:
                            self.check_space()
                            self.progress('copying-new-or-changed-files')
                    os.ftruncate(fd, expected['metadata']['size'])
                    fs.copy_attributes(source_fd, fd, expected['metadata'])
                    self.check_source(first, source_fd, source_parent, source_name)
                finally:
                    os.close(fd)
        sha = h.hexdigest()
        if self.trusted_source:
            fs.require(sha == self.trusted_source['manifest'][first]['sha256'], 'Trusted source data differs from its manifest')
        for name in paths[1:]:
            self.link_current(first, name)
        self.target_groups[first] = {'paths': paths, 'sha256': sha, 'readback': True}
        self.state['copied_files'] += len(paths)

    def copy_symlinks(self):
        for name, row in self.initial.items():
            md = row['metadata']
            if md['type'] != 'symlink':
                continue
            path = PurePosixPath(name)
            with fs.directory(self.source, str(path.parent)) as source_parent:
                before = fs.signature(os.stat(path.name, dir_fd=source_parent, follow_symlinks=False))
                if before != row['signature'] or os.readlink(path.name, dir_fd=source_parent) != md['target']:
                    raise fs.Changed('Source symlink changed')
                with fs.directory(self.data, str(path.parent)) as target_parent:
                    os.symlink(md['target'], path.name, dir_fd=target_parent)
                    os.chown(path.name, md['uid'], md['gid'], dir_fd=target_parent, follow_symlinks=False)
                    source_path = f'/proc/self/fd/{source_parent}/{path.name}'
                    target_path = f'/proc/self/fd/{target_parent}/{path.name}'
                    for attr in os.listxattr(source_path, follow_symlinks=False):
                        os.setxattr(target_path, attr, os.getxattr(source_path, attr, follow_symlinks=False), follow_symlinks=False)
                    os.utime(path.name, ns=(os.stat(path.name, dir_fd=source_parent, follow_symlinks=False).st_atime_ns, md['mtime_ns']),
                             dir_fd=target_parent, follow_symlinks=False)
                if before != fs.signature(os.stat(path.name, dir_fd=source_parent, follow_symlinks=False)):
                    raise fs.Changed('Source symlink changed while copying')

    def finish_directories(self):
        directories = sorted((p for p, r in self.initial.items() if r['metadata']['type'] == 'directory'),
                             key=lambda p: len(PurePosixPath(p).parts), reverse=True)
        for name in directories:
            with fs.directory(self.source, name) as source_fd:
                if fs.signature(os.fstat(source_fd)) != self.initial[name]['signature']:
                    raise fs.Changed('Source directory changed')
                with fs.directory(self.data, name) as target_fd:
                    fs.copy_attributes(source_fd, target_fd, self.initial[name]['metadata'])

    def build(self):
        self.progress('building-new-snapshot', groups_total=len(self.group_plan), groups_done=0)
        for index, (paths, candidate) in enumerate(self.group_plan, 1):
            if candidate is None:
                self.copy_group(paths)
            elif self.reuse_incomplete is not None:
                self.link_incomplete(paths, candidate)
            else:
                self.link_previous(paths, candidate)
            if time.monotonic() - self.last_progress > 15 or index == len(self.group_plan):
                self.integrity.commit()
                self.check_space()
                self.progress('building-new-snapshot', groups_done=index)
        self.copy_symlinks()
        self.finish_directories()
        fs.syncfs(self.data)

    def verify(self):
        self.progress('verifying-new-snapshot')
        destination = fs.scan(self.data, NAMES)
        fs.require(set(destination) == set(self.initial), 'Source and destination path sets differ')
        fs.require(all(destination[p]['metadata'] == r['metadata'] for p, r in self.initial.items()), 'Copied metadata differs')
        source_groups, target_groups = {}, {}
        for name, row in self.initial.items():
            if row['metadata']['type'] == 'file':
                a, b = tuple(row['signature'][:2]), tuple(destination[name]['signature'][:2])
                fs.require(source_groups.setdefault(a, b) == b and target_groups.setdefault(b, a) == a, 'Hard-link relationships differ')
        hashes = {}
        readback_bytes = 0
        readback_inodes = 0
        for first, group in self.target_groups.items():
            row = destination[first]
            with fs.regular(self.data, first) as (fd, parent, leaf):
                sig, md = fs.inspect(fd, parent, leaf)
                fs.require(sig == row['signature'] and md == self.initial[first]['metadata'], 'Destination changed during verification')
                if group['readback']:
                    fs.require(fs.digest_fd(fd, sig, cold=True) == group['sha256'], 'Copied file content mismatch')
                    readback_bytes += row['metadata']['size']
                    readback_inodes += 1
                    self.integrity.remember(sig, md, group['sha256'])
                else:
                    self.integrity.certify(fd, parent, leaf, md, group['sha256'])
                fs.inspect(fd, parent, leaf)
            for name in group['paths']:
                hashes[name] = group['sha256']
            if time.monotonic() - self.last_progress > 15:
                self.integrity.commit()
                self.progress('verifying-new-snapshot', verified_files=len(hashes),
                              fresh_destination_read_bytes=readback_bytes, fresh_destination_read_inodes=readback_inodes)
        self.integrity.commit()
        if self.reuse_incomplete is not None:
            fs.require(readback_inodes == len(self.groups), 'Incomplete seed retry did not read back every distinct file')
        self.progress('final-consistency-check')
        if fs.scan(self.source, NAMES) != self.initial:
            raise fs.Changed('Source tree changed; snapshot remains incomplete')
        if fs.scan(self.data, NAMES) != destination:
            raise fs.Changed('Destination tree changed; snapshot remains incomplete')
        if self.previous:
            previous_state = fs.scan(self.previous['path'] / 'data', NAMES)
            previous_manifest = self.previous['manifest']
            fs.require(set(previous_state) == set(previous_manifest) and
                       all(r['metadata'] == previous_manifest[p]['metadata'] for p, r in previous_state.items()),
                       'Previous snapshot paths or metadata changed')
            fs.require(fs.digest_file(self.previous['path'] / 'file-manifest.jsonl') ==
                       self.previous['complete']['verification']['manifest_sha256'], 'Previous snapshot manifest changed')
        database = sqlite3.connect(self.partial / 'verified.sqlite')
        database.execute('CREATE TABLE verified(path TEXT PRIMARY KEY,source TEXT,destination TEXT,metadata TEXT,sha256 TEXT)')
        try:
            with (self.partial / 'file-manifest.jsonl').open('x') as manifest:
                for name, row in sorted(self.initial.items()):
                    sha = hashes.get(name)
                    manifest.write(json.dumps({'path': name, **row['metadata'], 'sha256': sha}) + '\n')
                    database.execute('INSERT INTO verified VALUES (?,?,?,?,?)',
                                     (name, json.dumps(row['signature'][:5]), json.dumps(destination[name]['signature'][:5]),
                                      json.dumps(row['metadata']), sha))
                manifest.flush()
                os.fsync(manifest.fileno())
            database.commit()
        finally:
            database.close()
        return {'files': len(hashes), 'bytes': sum(r['metadata'].get('size', 0) for r in self.initial.values()),
                'entries': len(self.initial), 'manifest_sha256': fs.digest_file(self.partial / 'file-manifest.jsonl'),
                'content_hash': 'SHA-256', 'fresh_destination_read_bytes': readback_bytes,
                'fresh_destination_read_inodes': readback_inodes,
                'reused_file_hashes_inherited_from_verified_snapshot': True,
                'metadata_checked': ['type', 'mode', 'uid', 'gid', 'mtime_ns', 'size', 'xattrs/ACLs', 'symlink targets', 'hard-link relationships']}

    def execute(self):
        try:
            self.initialize()
            self.build()
            verified = self.verify()
            shutil.copy2(__file__, self.partial / 'snapshot-tool.py')
            shutil.copy2(Path(__file__).with_name('backup_fs.py'), self.partial / 'backup_fs.py')
            fs.syncfs(self.partial)
            self.check_space()
            result = {**self.state, 'phase': 'complete', 'passed': True, 'completed_utc': utc(),
                      'verification': verified, 'backup_available_bytes': shutil.disk_usage(self.destination).free,
                      'previous_snapshot_metadata_checked': self.previous is not None,
                      'consistency': 'Live file copy with stable source identities; databases have separate consistent recovery captures.'}
            fs.atomic_json(self.partial / 'COMPLETE.json', result)
            fs.atomic_json(self.partial / 'progress.json', result)
            fs.syncfs(self.partial)
            fs.require(not self.final.exists(), 'Final snapshot already exists')
            os.rename(self.partial, self.final)
            fs.syncfs(self.destination)
            print('SNAPSHOT_COMPLETE ' + json.dumps(result), flush=True)
            return result
        except BaseException as error:
            if self.created_partial and self.partial.is_dir():
                self.progress('failed', error=str(error))
            raise
        finally:
            if hasattr(self, 'integrity'):
                self.integrity.close()


def preflight(destination=DESTINATION, source=SOURCE, vault=False):
    fs.require(os.geteuid() == 0, 'Run on k3s-prod as root')
    needed = ['/mnt/backup', '/mnt/vault'] if vault else ['/mnt/primary', '/mnt/backup']
    for mount in needed:
        fs.require(os.path.ismount(mount), 'Required filesystem is not mounted')
        observed = subprocess.check_output(['findmnt', '-rn', '-o', 'UUID', '--target', mount], text=True).strip()
        fs.require(observed == UUIDS[mount], 'Filesystem UUID mismatch')
    for path in [source, *(source / name for name in NAMES)]:
        fs.require(path.resolve() == path and path.is_dir() and not path.is_symlink(), 'Unsafe source path')
    destination.mkdir(mode=0o700, exist_ok=True)
    fs.require(destination.resolve() == destination and not destination.is_symlink(), 'Unsafe destination')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--source-snapshot', help='Copy a completed Backup bulk snapshot to Vault')
    args = parser.parse_args()
    os.umask(0o077)
    source, destination, state = SOURCE, DESTINATION, STATE
    trusted, source_registry = None, None
    if args.source_snapshot:
        fs.require(re.fullmatch(r'\d{8}T\d{6}Z', args.source_snapshot), 'Invalid source snapshot identifier')
        source = DESTINATION / args.source_snapshot / 'data'
        destination = Path('/mnt/vault/homelab-bulk')
        state = Path('/mnt/vault/homelab-backup-state')
    preflight(destination, source, bool(args.source_snapshot))
    if args.source_snapshot:
        trusted = load_snapshot(DESTINATION / args.source_snapshot)
    state.mkdir(mode=0o700, exist_ok=True)
    fs.require(state.resolve() == state and not state.is_symlink(), 'Unsafe integrity-state root')
    with open('/run/lock/homelab-backup-operation.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            if trusted:
                source_registry = fs.Integrity(STATE / 'integrity.sqlite')
            previous = latest_snapshot(destination)
            Snapshot(args.run, source, destination, state, previous, trusted, source_registry).execute()
        finally:
            if source_registry:
                source_registry.close()


if __name__ == '__main__':
    main()
