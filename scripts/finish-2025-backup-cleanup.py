#!/usr/bin/env python3
"""One-time removal of the two 2025 backups except their preview trees.

Only frozen, explicit entries can be unlinked or removed as empty directories.
Protected paths and their ancestors have independent checks at every boundary.
"""
import argparse
import collections
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import time

BACKUP = Path('/mnt/backup')
ROOTS = (BACKUP / 'backup-20250825-230743', BACKUP / 'backup-20250826-060646')
KEEP = 'k3s-storage/nextcloud-userdata/appdata_ocyzpaqx2pdy/preview'
REPORTS = BACKUP / 'homelab-backup-reports'
REFERENCE = BACKUP / 'homelab-bulk/20261207T160553Z'
UUID = '0a9b9252-ee36-4fd4-94f9-72c2de8e49e8'
HELPER = Path('/usr/local/lib/homelab-backup/audit-2025-backups.py')
HELPER_SHA = 'fc6e7c428bfbf6a499ce7062f615a2183a62d082e3edbd0e2b14e14d3709f7be'


def require(value, message):
    if not value:
        raise RuntimeError(message)


def sha_file(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def role(relative):
    if relative == '.' or KEEP.startswith(relative + '/'):
        return 'ancestor'
    if relative == KEEP or relative.startswith(KEEP + '/'):
        return 'keep'
    return 'delete'


def validate_relative(relative):
    require(relative == '.' or (not relative.startswith('/') and
            str(PurePosixPath(relative)) == relative and
            all(p not in ['.', '..'] for p in PurePosixPath(relative).parts)), 'Unsafe relative path')


def directory_id(signature):
    return [signature[i] for i in [0, 1, 5, 6, 7]]


def load_helper():
    require(not HELPER.is_symlink() and sha_file(HELPER) == HELPER_SHA, 'Helper checksum mismatch')
    spec = importlib.util.spec_from_file_location('audited_helpers', HELPER)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper


def preflight(helper):
    require(os.geteuid() == 0 and os.path.ismount(BACKUP), 'Root and mounted Backup required')
    uuid = subprocess.check_output(['findmnt', '-rn', '-o', 'UUID', '--target', str(BACKUP)], text=True).strip()
    require(uuid == UUID, 'Wrong Backup filesystem')
    mounts = subprocess.check_output(['findmnt', '-rn', '-o', 'TARGET'], text=True).splitlines()
    for mount in mounts:
        require(not any(mount == str(r) or mount.startswith(str(r) + '/') for r in ROOTS), 'Mount inside an old backup refused')
    device = BACKUP.stat().st_dev
    for path in [*ROOTS, *(r / KEEP for r in ROOTS), REPORTS, REFERENCE]:
        require(path.is_dir() and not path.is_symlink() and path.resolve() == path and path.stat().st_dev == device,
                'Unsafe fixed root: ' + str(path))
    require(shutil.disk_usage(BACKUP).free > 2**30, 'Insufficient journal space')
    marker = helper.inspect_file(REFERENCE, 'COMPLETE.json', hash_contents=True)
    complete = json.loads((REFERENCE / 'COMPLETE.json').read_text())
    require(complete.get('passed') is True and complete.get('phase') == 'complete', 'Recent snapshot did not pass')
    manifest = helper.inspect_file(REFERENCE, 'file-manifest.jsonl', hash_contents=True)
    require(manifest['sha256'] == complete['verification']['manifest_sha256'], 'Recent snapshot manifest differs')
    return {'complete_sha256': marker['sha256'], 'manifest_sha256': manifest['sha256']}


@contextlib.contextmanager
def open_dir(helper, root_index, relative, baseline=None):
    validate_relative(relative)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NOATIME
    fd = os.open(ROOTS[root_index], flags)
    try:
        path = '.'
        if baseline is not None:
            require(directory_id(helper.signature(os.fstat(fd))) == directory_id(baseline[(root_index, path)]['signature']), 'Root directory changed')
        device = os.fstat(fd).st_dev
        if relative != '.':
            for component in PurePosixPath(relative).parts:
                child = os.open(component, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                path = component if path == '.' else path + '/' + component
                require(os.fstat(fd).st_dev == device, 'Nested filesystem refused')
                if baseline is not None:
                    expected = baseline[(root_index, path)]
                    require(expected['kind'] == 'directory' and directory_id(helper.signature(os.fstat(fd))) == directory_id(expected['signature']), 'Ancestor directory changed')
        yield fd
    finally:
        os.close(fd)


def xattrs(fd):
    return {name: hashlib.sha256(os.getxattr(fd, name)).hexdigest() for name in sorted(os.listxattr(fd))}


def inventory(helper):
    result = {}
    hash_cache = {}
    device = BACKUP.stat().st_dev
    for index, root in enumerate(ROOTS):
        def fail(error):
            raise error
        for parent, dirs, files, parent_fd in os.fwalk(root, follow_symlinks=False, onerror=fail):
            require(os.fstat(parent_fd).st_dev == device, 'Nested filesystem refused')
            entries = [('.', os.fstat(parent_fd))]
            for name in list(dirs):
                s = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
                require(s.st_dev == device, 'Nested filesystem refused')
                if not stat.S_ISDIR(s.st_mode):
                    dirs.remove(name)
                    entries.append((name, s))
            entries.extend((name, os.stat(name, dir_fd=parent_fd, follow_symlinks=False)) for name in files)
            for name, s in entries:
                path = Path(parent) if name == '.' else Path(parent) / name
                relative = str(path.relative_to(root))
                validate_relative(relative)
                kind = 'file' if stat.S_ISREG(s.st_mode) else 'directory' if stat.S_ISDIR(s.st_mode) else 'symlink' if stat.S_ISLNK(s.st_mode) else 'special'
                require(kind != 'special', 'Special file refused')
                protection = role(relative)
                require(protection != 'ancestor' or kind == 'directory', 'Protected ancestor is not a directory')
                row = {'root': index, 'path': relative, 'kind': kind, 'role': protection,
                       'signature': helper.signature(s), 'nlink': s.st_nlink}
                if kind == 'symlink':
                    row['target'] = os.readlink(name, dir_fd=parent_fd)
                if protection == 'keep':
                    if kind == 'file':
                        key = tuple(row['signature'])
                        current = helper.inspect_file(root, relative, row['signature'], key not in hash_cache)
                        if key not in hash_cache:
                            hash_cache[key] = current['sha256']
                        row.update(metadata=current['metadata'], sha256=hash_cache[key])
                    elif kind == 'directory':
                        row['xattrs'] = xattrs(parent_fd)
                require((index, relative) not in result, 'Duplicate inventory entry')
                result[(index, relative)] = row
    return result


def validate_links(rows):
    groups = collections.defaultdict(list)
    for row in rows.values():
        if row['kind'] == 'file':
            groups[tuple(row['signature'][:2])].append(row)
    for group in groups.values():
        require(all(row['nlink'] == len(group) for row in group), 'Regular file has links outside the two old backups')
        require(all(row['signature'] == group[0]['signature'] for row in group), 'Hard-linked file changed during inventory')
        require(not ({row['role'] for row in group} == {'keep', 'delete'}), 'Protected preview has a disposable hard-link alias')


def prepare(helper, output, reference):
    require(not output.exists(), 'Output already exists')
    rows = inventory(helper)
    validate_links(rows)
    for index in range(2):
        protected = [r for r in rows.values() if r['root'] == index and r['role'] == 'keep' and r['kind'] == 'file']
        require(protected, 'Empty protected preview subtree')
    output.mkdir(mode=0o700)
    with (output / 'plan.jsonl').open('x') as stream:
        for key, row in sorted(rows.items()):
            stream.write(json.dumps(row) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    unique = {tuple(r['signature'][:2]): r for r in rows.values() if r['kind'] == 'file'}
    counts = {action: dict(collections.Counter(r['kind'] for r in rows.values() if r['role'] == action)) for action in ['delete', 'keep', 'ancestor']}
    summary = {'prepared_utc': helper.utc(), 'roots': [str(r) for r in ROOTS], 'keep': KEEP,
               'plan_sha256': sha_file(output / 'plan.jsonl'), 'tool_sha256': sha_file(Path(__file__)),
               'reference': reference, 'counts': counts,
               'unique_file_bytes_to_remove': sum(r['signature'][2] for r in unique.values() if r['role'] == 'delete'),
               'protected_unique_file_bytes': sum(r['signature'][2] for r in unique.values() if r['role'] == 'keep')}
    helper.atomic_json(output / 'PREPARED.json', summary)
    print(json.dumps(summary), flush=True)


def entry_batches(items):
    start = 0
    while start < len(items):
        end = min(start + 100, len(items))
        if items[start]['kind'] == 'directory':
            depth = len(PurePosixPath(items[start]['path']).parts)
            # Persist and close child-directory parents before unlinking those
            # parents at the next depth. A batch never crosses directory levels.
            while len(PurePosixPath(items[end - 1]['path']).parts) != depth:
                end -= 1
        yield end, items[start:end]
        start = end


def execute(helper, output, expected_sha, reference):
    require(output.is_dir() and not output.is_symlink() and output.resolve() == output, 'Unsafe report directory')
    prepared = json.loads((output / 'PREPARED.json').read_text())
    require(prepared['plan_sha256'] == expected_sha == sha_file(output / 'plan.jsonl'), 'Frozen plan checksum mismatch')
    require(prepared['tool_sha256'] == sha_file(Path(__file__)), 'Execution tool changed')
    require(prepared['roots'] == [str(r) for r in ROOTS] and prepared['keep'] == KEEP and prepared['reference'] == reference, 'Frozen scope changed')
    require(not (output / 'deletions.jsonl').exists() and not (output / 'COMPLETE.json').exists(), 'Execution already attempted')
    baseline = {}
    with (output / 'plan.jsonl').open() as stream:
        for line in stream:
            row = json.loads(line)
            require(row['root'] in [0, 1], 'Invalid backup index')
            validate_relative(row['path'])
            require(row['role'] == role(row['path']), 'Protected-path classification changed')
            key = (row['root'], row['path'])
            require(key not in baseline, 'Duplicate plan entry')
            baseline[key] = row
    state = {'started_utc': helper.utc(), 'plan_sha256': expected_sha, 'deleted_files': 0,
             'deleted_symlinks': 0, 'deleted_directories': 0, 'available_bytes_before': shutil.disk_usage(BACKUP).free}
    def progress(phase, **values):
        state.update(phase=phase, updated_utc=helper.utc(), **values)
        helper.atomic_json(output / 'progress.json', state)
        print(json.dumps(state), flush=True)
    try:
        progress('rechecking-frozen-inventory-and-preview-hashes')
        require(inventory(helper) == baseline, 'Current inventory or protected content differs from frozen plan')
        validate_links(baseline)
        require(preflight(helper) == reference, 'Reference snapshot or mount changed')
        files = [r for r in baseline.values() if r['role'] == 'delete' and r['kind'] != 'directory']
        directories = sorted((r for r in baseline.values() if r['role'] == 'delete' and r['kind'] == 'directory'),
                             key=lambda r: (-len(PurePosixPath(r['path']).parts), r['root'], r['path']))
        inode_state = {tuple(r['signature'][:2]): (r['signature'], r['nlink']) for r in baseline.values() if r['kind'] == 'file'}
        helper.atomic_json(output / 'VERIFIED.json', {**state, 'all_preview_hashes_and_metadata_verified': True,
                           'no_external_regular_hard_links': True, 'reference': reference})
        with (output / 'deletions.jsonl').open('x') as journal:
            for phase, items in [('deleting-files-and-symlinks', files), ('removing-empty-unprotected-directories', directories)]:
                progress(phase, phase_total=len(items), phase_done=0)
                for end, batch in entry_batches(items):
                    journal.write(json.dumps({'event': 'intent', 'entries': [[r['root'], r['path'], r['kind']] for r in batch]}) + '\n')
                    journal.flush()
                    os.fsync(journal.fileno())
                    with contextlib.ExitStack() as stack:
                        parents = {}
                        try:
                            for row in batch:
                                remove_entry(helper, row, baseline, inode_state, parents, stack)
                                journal.write(json.dumps({'event': 'deleted', 'root': row['root'], 'path': row['path'], 'kind': row['kind']}) + '\n')
                                counter = 'deleted_files' if row['kind'] == 'file' else 'deleted_symlinks' if row['kind'] == 'symlink' else 'deleted_directories'
                                state[counter] += 1
                        finally:
                            # Each batch has a durable intent; persist changed parents
                            # before the durable completion records for this batch.
                            for parent_fd in parents.values():
                                os.fsync(parent_fd)
                            journal.flush()
                            os.fsync(journal.fileno())
                    progress(phase, phase_done=end)
        progress('verifying-only-protected-trees-remain')
        final = inventory(helper)
        retained = {key: row for key, row in baseline.items() if row['role'] != 'delete'}
        require(set(final) == set(retained), 'Unexpected or missing paths after cleanup')
        for key, row in retained.items():
            current = final[key]
            if row['role'] == 'keep':
                require(current == row, 'Protected preview content or metadata changed')
            else:
                require(current['kind'] == 'directory' and directory_id(current['signature']) == directory_id(row['signature']), 'Necessary parent directory changed identity')
        require(preflight(helper) == reference, 'Recent snapshot or mount changed after cleanup')
        require(sha_file(output / 'plan.jsonl') == expected_sha, 'Plan changed during cleanup')
        expected_counts = prepared['counts']['delete']
        require(state['deleted_files'] == expected_counts.get('file', 0) and
                state['deleted_symlinks'] == expected_counts.get('symlink', 0) and
                state['deleted_directories'] == expected_counts.get('directory', 0), 'Deletion counts disagree')
        state.update(phase='complete', passed=True, completed_utc=helper.utc(), keep=KEEP,
                     protected_counts=prepared['counts']['keep'], necessary_parent_directories=prepared['counts']['ancestor']['directory'],
                     protected_unique_file_bytes=prepared['protected_unique_file_bytes'],
                     protected_sha256_and_metadata_unchanged=True, only_preview_trees_and_necessary_parents_remain=True,
                     recent_snapshot_control_files_unchanged=True, available_bytes_after=shutil.disk_usage(BACKUP).free,
                     journal_sha256=sha_file(output / 'deletions.jsonl'))
        helper.atomic_json(output / 'COMPLETE.json', state)
        helper.atomic_json(output / 'progress.json', state)
        print('CLEANUP_COMPLETE ' + json.dumps(state), flush=True)
    except BaseException as error:
        progress('failed', error=str(error))
        raise


def remove_entry(helper, row, baseline, inode_state, parents, stack):
    validate_relative(row['path'])
    require(row['root'] in [0, 1] and role(row['path']) == row['role'] == 'delete', 'Protected or invalid deletion target refused')
    path = PurePosixPath(row['path'])
    parent_key = (row['root'], str(path.parent))
    if parent_key not in parents:
        parents[parent_key] = stack.enter_context(open_dir(helper, *parent_key, baseline))
    parent = parents[parent_key]
    current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
    if row['kind'] == 'directory':
        require(stat.S_ISDIR(current.st_mode) and directory_id(helper.signature(current)) == directory_id(row['signature']), 'Directory identity changed')
        os.rmdir(path.name, dir_fd=parent)
    elif row['kind'] == 'symlink':
        require(stat.S_ISLNK(current.st_mode) and helper.signature(current) == row['signature'] and
                os.readlink(path.name, dir_fd=parent) == row['target'], 'Symlink changed')
        os.unlink(path.name, dir_fd=parent)
    elif row['kind'] == 'file':
        key = tuple(row['signature'][:2])
        expected_sig, expected_links = inode_state[key]
        require(stat.S_ISREG(current.st_mode) and helper.signature(current) == expected_sig and current.st_nlink == expected_links, 'File changed before deletion')
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME, dir_fd=parent)
        try:
            require(helper.signature(os.fstat(fd)) == expected_sig and os.fstat(fd).st_nlink == expected_links and
                    helper.signature(os.stat(path.name, dir_fd=parent, follow_symlinks=False)) == expected_sig, 'File changed at deletion boundary')
            os.unlink(path.name, dir_fd=parent)
            after = os.fstat(fd)
            require(after.st_nlink == expected_links - 1 and
                    all(helper.signature(after)[i] == expected_sig[i] for i in range(8) if i != 4), 'Unexpected inode change')
            inode_state[key] = (helper.signature(after), after.st_nlink)
        finally:
            os.close(fd)
    else:
        raise RuntimeError('Unsupported deletion kind')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--prepare', action='store_true')
    modes.add_argument('--execute', action='store_true')
    parser.add_argument('--plan-sha256')
    args = parser.parse_args()
    require(re.fullmatch(r'\d{8}T\d{6}Z', args.run), 'Invalid run identifier')
    require(not args.execute or args.plan_sha256 and re.fullmatch('[a-f0-9]{64}', args.plan_sha256), 'Execution requires reviewed plan checksum')
    os.umask(0o077)
    helper = load_helper()
    output = REPORTS / ('2025-final-cleanup-' + args.run)
    with open('/run/lock/homelab-2025-audit.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        reference = preflight(helper)
        if args.prepare:
            prepare(helper, output, reference)
        else:
            execute(helper, output, args.plan_sha256, reference)


if __name__ == '__main__':
    main()
