#!/usr/bin/env python3
"""Delete only a frozen intersection of two audited 2025 backups.

Preparation never deletes. Execution requires the exact plan checksum, rereads
all selected contents and reference contents, and unlinks only explicit files.
There is no recursive deletion, directory removal, glob, or automatic restart.
"""
import argparse
import concurrent.futures
import contextlib
import datetime
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import subprocess
import time

BACKUP = Path('/mnt/backup')
ROOTS = tuple(BACKUP / name for name in ('backup-20250825-230743', 'backup-20250826-060646'))
REFERENCE = BACKUP / 'homelab-bulk/20261207T160553Z'
AUDIT = BACKUP / 'homelab-backup-reports/2025-audit-20261208T034423Z'
REPORTS = BACKUP / 'homelab-backup-reports'
UUID = '0a9b9252-ee36-4fd4-94f9-72c2de8e49e8'
HELPER = Path('/usr/local/lib/homelab-backup/audit-2025-backups.py')
HELPER_SHA = 'fc6e7c428bfbf6a499ce7062f615a2183a62d082e3edbd0e2b14e14d3709f7be'


def sha_file(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def load_helper():
    if HELPER.is_symlink() or sha_file(HELPER) != HELPER_SHA:
        raise RuntimeError('Audited helper checksum mismatch')
    spec = importlib.util.spec_from_file_location('audit_helpers', HELPER)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper


def relative_path(value):
    parts = PurePosixPath(value).parts
    if not parts or value.startswith('/') or '..' in parts or '.' in parts or str(PurePosixPath(value)) != value:
        raise RuntimeError('Unsafe relative file path')
    return value


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def preflight(helper):
    require(os.geteuid() == 0 and os.path.ismount(BACKUP), 'Root and mounted Backup required')
    uuid = subprocess.check_output(['findmnt', '-rn', '-o', 'UUID', '--target', str(BACKUP)], text=True).strip()
    require(uuid == UUID, 'Backup UUID mismatch')
    device = BACKUP.stat().st_dev
    for path in [*ROOTS, REFERENCE, REFERENCE / 'data', REPORTS, AUDIT]:
        require(not path.is_symlink() and path.resolve() == path and path.is_dir()
                and path.stat().st_dev == device, 'Unsafe fixed root: ' + str(path))
    require(shutil.disk_usage(BACKUP).free >= 2 * 2**30, 'Insufficient journal space')
    complete = json.loads((REFERENCE / 'COMPLETE.json').read_text())
    require(complete.get('passed') is True and complete.get('phase') == 'complete', 'Recent snapshot is not verified')
    current = helper.inspect_file(REFERENCE, 'file-manifest.jsonl', hash_contents=True)
    require(current['sha256'] == complete['verification']['manifest_sha256'], 'Recent manifest changed')
    return current['sha256']


def check_group(helper, group):
    relative_path(group['relative'])
    relative_path(group['reference']['relative'])
    states = []
    for root, expected in zip(ROOTS, group['old'], strict=True):
        current = helper.inspect_file(root, group['relative'], expected['signature'])
        require(current['metadata'] == expected['metadata'], 'Old metadata changed')
        with helper.open_beneath(root, group['relative']) as (fd, parent, name):
            require(helper.signature(os.fstat(fd)) == expected['signature'] and os.fstat(fd).st_nlink == 2,
                    'Unexpected old file identity or link count')
        states.append(current['signature'])
    require(states[0][:2] == states[1][:2], 'Old pair no longer shares the same inode')
    reference = group['reference']
    current = helper.inspect_file(REFERENCE / 'data', reference['relative'], reference['signature'])
    require(current['metadata'] == reference['metadata'], 'Reference metadata changed')
    require(current['signature'][:2] != states[0][:2], 'Reference shares an old inode')


def prepare(helper, output, manifest_sha):
    require(not output.exists(), 'Report directory already exists')
    audit = json.loads((AUDIT / 'COMPLETE.json').read_text())
    require(audit.get('passed') is True and audit['issues'] == 0 and audit['unresolved_paths'] == 0,
            'Source audit did not pass')
    require(audit['roots'] == [str(root) for root in ROOTS] and audit['reference'] == str(REFERENCE), 'Audit scope mismatch')
    require(audit['reference_manifest_sha256'] == manifest_sha, 'Reference baseline mismatch')
    pairs = {}
    digest = hashlib.sha256()
    count = 0
    with (AUDIT / 'matches.jsonl').open('rb') as stream:
        for line in stream:
            digest.update(line)
            row = json.loads(line)
            require(row['contents_identical'] is True, 'Nonidentical record in audit')
            owners = [i for i, root in enumerate(ROOTS) if row['backup_path'].startswith(str(root) + '/')]
            require(len(owners) == 1, 'Audit path outside allowed old roots')
            owner = owners[0]
            relative = relative_path(row['backup_path'][len(str(ROOTS[owner])) + 1:])
            require(owner not in pairs.setdefault(relative, {}), 'Duplicate audited path')
            pairs[relative][owner] = row
            count += 1
    require(count == audit['matched_paths'] and digest.hexdigest() == audit['matches_jsonl_sha256'], 'Audit results checksum mismatch')
    groups = []
    with sqlite3.connect((AUDIT / 'audit.sqlite').as_uri() + '?mode=ro', uri=True) as db:
        for relative, pair in sorted(pairs.items()):
            if set(pair) != {0, 1}:
                continue
            a, b = pair[0], pair[1]
            require((a['size_bytes'], a['sha256'], a['matching_snapshot_path']) ==
                    (b['size_bytes'], b['sha256'], b['matching_snapshot_path']), 'Old pair contents disagree')
            require(re.fullmatch('[a-f0-9]{64}', a['sha256']) is not None, 'Invalid file checksum')
            old = []
            for root in ROOTS:
                entry = db.execute('SELECT signature,metadata FROM entries WHERE path=? AND kind=\'file\'',
                                   (str(root / relative),)).fetchone()
                require(entry is not None, 'Missing old audit entry')
                old.append({'signature': json.loads(entry[0]), 'metadata': json.loads(entry[1])})
            ref = db.execute('SELECT path,signature,metadata FROM verified_reference WHERE size=? AND sha256=?',
                             (a['size_bytes'], a['sha256'])).fetchone()
            require(ref is not None and str(REFERENCE / 'data' / ref[0]) == a['matching_snapshot_path'], 'Reference proof mismatch')
            group = {'relative': relative, 'size': a['size_bytes'], 'sha256': a['sha256'], 'old': old,
                     'reference': {'relative': relative_path(ref[0]), 'signature': json.loads(ref[1]), 'metadata': json.loads(ref[2])}}
            require(all(item['signature'][2] == group['size'] for item in old) and
                    group['reference']['signature'][2] == group['size'], 'File sizes disagree with audit')
            check_group(helper, group)
            groups.append(group)
        require(groups, 'Empty intersection')
        old_ids = [tuple(group['old'][0]['signature'][:2]) for group in groups]
        require(len(set(old_ids)) == len(groups), 'Unexpected extra hard links among selected pairs')
        output.mkdir(mode=0o700)
        baseline = output / 'baseline.jsonl'
        with baseline.open('x') as stream:
            for path, kind, signature, metadata in db.execute('SELECT path,kind,signature,metadata FROM entries ORDER BY path'):
                stream.write(json.dumps({'path': path, 'kind': kind, 'signature': json.loads(signature), 'metadata': json.loads(metadata)}) + '\n')
    plan = {'run': output.name, 'prepared_utc': utc(), 'roots': [str(r) for r in ROOTS], 'reference': str(REFERENCE),
            'tool_sha256': sha_file(Path(__file__)),
            'audit': str(AUDIT), 'audit_matches_sha256': digest.hexdigest(), 'reference_manifest_sha256': manifest_sha,
            'baseline_sha256': sha_file(baseline), 'groups': groups, 'groups_count': len(groups),
            'paths_to_delete': len(groups) * 2, 'unique_logical_bytes': sum(g['size'] for g in groups),
            'single_backup_matches_excluded': count - 2 * len(groups)}
    helper.atomic_json(output / 'plan.json', plan)
    receipt = {k: v for k, v in plan.items() if k != 'groups'}
    receipt['plan_sha256'] = sha_file(output / 'plan.json')
    helper.atomic_json(output / 'PREPARED.json', receipt)
    print(json.dumps(receipt), flush=True)


def check_tree(helper, baseline, deleted):
    remaining = set(baseline) - deleted
    require(deleted <= set(baseline), 'Deletion list is outside baseline')
    device = BACKUP.stat().st_dev
    for root in ROOTS:
        def fail(error):
            raise error
        for parent, dirs, files, parent_fd in os.fwalk(root, follow_symlinks=False, onerror=fail):
            require(os.fstat(parent_fd).st_dev == device, 'Nested filesystem refused')
            names = ['.'] + files
            for name in list(dirs):
                if not stat.S_ISDIR(os.stat(name, dir_fd=parent_fd, follow_symlinks=False).st_mode):
                    dirs.remove(name)
                    names.append(name)
            for name in names:
                path = str(Path(parent) if name == '.' else Path(parent) / name)
                require(path in remaining, 'Unexpected, duplicate, or undeleted path: ' + path)
                remaining.remove(path)
                expected = baseline[path]
                s = os.fstat(parent_fd) if name == '.' else os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
                signature = helper.signature(s)
                if expected['kind'] == 'directory':
                    require(stat.S_ISDIR(s.st_mode) and all(signature[i] == expected['signature'][i] for i in [0, 1, 5, 6, 7]), 'Directory identity changed')
                elif expected['kind'] == 'file':
                    require(stat.S_ISREG(s.st_mode) and signature == expected['signature'], 'Unselected or pending file changed: ' + path)
                    current = helper.inspect_file(root, str(Path(path).relative_to(root)), expected['signature'])
                    require(current['metadata'] == expected['metadata'], 'File metadata changed: ' + path)
                elif expected['kind'] == 'symlink':
                    require(stat.S_ISLNK(s.st_mode) and signature == expected['signature'] and
                            os.readlink(name, dir_fd=parent_fd) == expected['metadata']['target'], 'Symlink changed')
                else:
                    raise RuntimeError('Unsupported baseline entry')
    require(not remaining, 'Missing baseline paths: ' + str(len(remaining)))


def append_journal(stream, value):
    stream.write(json.dumps(value) + '\n')
    stream.flush()
    os.fsync(stream.fileno())


def delete_pair(helper, group, journal):
    """The only deletion operation: two checked regular entries, no traversal."""
    relative_path(group['relative'])
    relative_path(group['reference']['relative'])
    with contextlib.ExitStack() as stack:
        opened = [stack.enter_context(helper.open_beneath(root, group['relative'])) for root in ROOTS]
        ref_fd, ref_parent, ref_name = stack.enter_context(helper.open_beneath(REFERENCE / 'data', group['reference']['relative']))
        for (fd, parent, name), expected in zip(opened, group['old'], strict=True):
            require(helper.signature(os.fstat(fd)) == expected['signature'] and os.fstat(fd).st_nlink == 2 and
                    helper.signature(os.stat(name, dir_fd=parent, follow_symlinks=False)) == expected['signature'] and
                    helper.file_metadata(fd) == expected['metadata'], 'Old pair changed before deletion')
        require(group['old'][0]['signature'][:2] == group['old'][1]['signature'][:2], 'Old pair is not hard linked')
        ref_signature = helper.signature(os.fstat(ref_fd))
        require(ref_signature == group['reference']['signature'] and ref_signature[:2] != group['old'][0]['signature'][:2] and
                helper.file_metadata(ref_fd) == group['reference']['metadata'] and
                helper.signature(os.stat(ref_name, dir_fd=ref_parent, follow_symlinks=False)) == ref_signature,
                'Reference changed before deletion')
        # Timestamp granularity can hide an immediate same-size rewrite in a
        # fixture (or a concurrent writer). Recheck bytes on the anchored FDs,
        # rather than treating matching stat signatures as content proof here.
        for fd in [opened[0][0], ref_fd]:
            digest = hashlib.sha256()
            while True:
                block = os.read(fd, 8 * 2**20)
                if not block:
                    break
                digest.update(block)
            require(digest.hexdigest() == group['sha256'], 'Contents changed immediately before deletion')
        paths = [str(root / group['relative']) for root in ROOTS]
        append_journal(journal, {'event': 'intent', 'utc': utc(), 'paths': paths, 'sha256': group['sha256'], 'size': group['size']})
        for index, ((fd, parent, name), expected) in enumerate(zip(opened, group['old'], strict=True)):
            current = helper.signature(os.fstat(fd))
            if index == 0:
                require(current == expected['signature'], 'First link changed')
            else:
                # Unlinking the first hard link changes this shared inode's ctime.
                require(all(current[i] == expected['signature'][i] for i in range(8) if i != 4), 'Second link changed')
            require(os.fstat(fd).st_nlink == 2 - index and helper.file_metadata(fd) == expected['metadata'] and
                    helper.signature(os.stat(name, dir_fd=parent, follow_symlinks=False)) == current,
                    'Link changed immediately before unlink')
            require(helper.signature(os.fstat(ref_fd)) == ref_signature and
                    helper.signature(os.stat(ref_name, dir_fd=ref_parent, follow_symlinks=False)) == ref_signature,
                    'Reference changed immediately before unlink')
            os.unlink(name, dir_fd=parent)
            os.fsync(parent)
            append_journal(journal, {'event': 'deleted', 'utc': utc(), 'path': paths[index], 'sha256': group['sha256'], 'size': group['size']})
        require(all(os.fstat(fd).st_nlink == 0 for fd, _, _ in opened), 'Unexpected remaining hard link')
        require(helper.signature(os.fstat(ref_fd)) == ref_signature, 'Reference changed during deletion')


def execute(helper, output, plan_sha, manifest_sha):
    require(output.is_dir() and not output.is_symlink() and output.resolve() == output, 'Unsafe report directory')
    require(sha_file(output / 'plan.json') == plan_sha, 'Plan checksum differs from reviewed plan')
    plan = json.loads((output / 'plan.json').read_text())
    require(sha_file(Path(__file__)) == plan['tool_sha256'], 'Execution tool differs from prepared plan')
    require(plan['roots'] == [str(r) for r in ROOTS] and plan['reference'] == str(REFERENCE)
            and plan['audit'] == str(AUDIT) and plan['reference_manifest_sha256'] == manifest_sha, 'Frozen scope mismatch')
    require(sha_file(output / 'baseline.jsonl') == plan['baseline_sha256'], 'Baseline checksum changed')
    require(not (output / 'deletions.jsonl').exists() and not (output / 'COMPLETE.json').exists(), 'Execution already attempted; refuse automatic repeat')
    groups = plan['groups']
    require(len(groups) == plan['groups_count'] and 2 * len(groups) == plan['paths_to_delete'], 'Plan counts differ')
    require(sum(group['size'] for group in groups) == plan['unique_logical_bytes'], 'Plan byte total differs')
    allowed = {str(root / relative_path(g['relative'])) for g in groups for root in ROOTS}
    require(len(allowed) == plan['paths_to_delete'], 'Duplicate deletion paths')
    baseline = {}
    with (output / 'baseline.jsonl').open() as stream:
        for line in stream:
            row = json.loads(line)
            require(row['path'] not in baseline, 'Duplicate baseline path')
            baseline[row['path']] = row
    state = {'run': output.name, 'started_utc': utc(), 'plan_sha256': plan_sha,
             'groups_total': len(groups), 'paths_total': len(allowed), 'unique_logical_bytes': plan['unique_logical_bytes'],
             'deleted_paths': 0, 'deleted_groups': 0, 'bytes_read': 0}
    def progress(phase, **extra):
        state.update(phase=phase, updated_utc=utc(), **extra)
        helper.atomic_json(output / 'progress.json', state)
        print(json.dumps(state), flush=True)
    # List append is atomic in CPython; workers only record byte increments here.
    increments = []
    def count_bytes(size):
        increments.append(size)
    def verify_pool(jobs, worker, phase):
        done = 0
        iterator = iter(jobs)
        last = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            pending = {pool.submit(worker, job) for job in [next(iterator, None) for _ in range(min(4, len(jobs)))] if job is not None}
            while pending:
                ready, pending = concurrent.futures.wait(pending, timeout=15, return_when=concurrent.futures.FIRST_COMPLETED)
                for future in ready:
                    future.result()
                    done += 1
                    job = next(iterator, None)
                    if job is not None:
                        pending.add(pool.submit(worker, job))
                if time.monotonic() - last >= 15 or not pending:
                    state['bytes_read'] = sum(increments)
                    progress(phase, files_done=done, files_total=len(jobs))
                    last = time.monotonic()
    try:
        progress('checking-original-inventory', available_bytes_before=shutil.disk_usage(BACKUP).free)
        check_tree(helper, baseline, set())
        def verify_old(group):
            check_group(helper, group)
            result = helper.inspect_file(ROOTS[0], group['relative'], group['old'][0]['signature'], True, count_bytes)
            require(result['sha256'] == group['sha256'], 'Old contents no longer match audit')
            check_group(helper, group)
        verify_pool(groups, verify_old, 'rehashing-old-files')
        references = {}
        for group in groups:
            references.setdefault((group['size'], group['sha256']), group)
        def verify_reference(group):
            ref = group['reference']
            result = helper.inspect_file(REFERENCE / 'data', ref['relative'], ref['signature'], True, count_bytes)
            require(result['sha256'] == group['sha256'] and result['metadata'] == ref['metadata'], 'Recent contents or metadata changed')
        verify_pool(list(references.values()), verify_reference, 'rehashing-recent-matches')
        progress('checking-all-proofs-before-deletion')
        check_tree(helper, baseline, set())
        for group in groups:
            check_group(helper, group)
        require(preflight(helper) == manifest_sha, 'Mount or snapshot baseline changed')
        require(sha_file(output / 'plan.json') == plan_sha, 'Plan changed during verification')
        helper.atomic_json(output / 'VERIFIED.json', {**state, 'all_selected_old_contents_reread': True,
                           'all_matching_reference_contents_reread': True, 'distinct_reference_contents': len(references), 'verified_utc': utc()})
        progress('deleting-verified-pairs')
        deleted = set()
        with (output / 'deletions.jsonl').open('x') as journal:
            for index, group in enumerate(groups, 1):
                delete_pair(helper, group, journal)
                deleted.update(str(root / group['relative']) for root in ROOTS)
                state.update(deleted_groups=index, deleted_paths=2 * index)
                if index % 100 == 0 or index == len(groups):
                    progress('deleting-verified-pairs')
        require(deleted == allowed, 'Deleted set differs from frozen allowlist')
        progress('checking-surviving-inventory')
        check_tree(helper, baseline, deleted)
        for group in references.values():
            ref = group['reference']
            current = helper.inspect_file(REFERENCE / 'data', ref['relative'], ref['signature'])
            require(current['metadata'] == ref['metadata'], 'Reference changed after deletion')
        require(preflight(helper) == manifest_sha, 'Final mount or snapshot verification failed')
        state.update(phase='complete', passed=True, completed_utc=utc(),
                     available_bytes_after=shutil.disk_usage(BACKUP).free, surviving_regular_paths=sum(r['kind'] == 'file' for p, r in baseline.items() if p not in deleted),
                     all_unselected_entries_preserved=True, all_directories_preserved=True, reference_preserved=True,
                     deletions_jsonl_sha256=sha_file(output / 'deletions.jsonl'))
        helper.atomic_json(output / 'COMPLETE.json', state)
        helper.atomic_json(output / 'progress.json', state)
        print('PRUNE_COMPLETE ' + json.dumps(state), flush=True)
    except BaseException as error:
        progress('failed', error=str(error))
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--prepare', action='store_true')
    mode.add_argument('--execute', action='store_true')
    parser.add_argument('--plan-sha256')
    args = parser.parse_args()
    require(re.fullmatch(r'\d{8}T\d{6}Z', args.run) is not None, 'Invalid run identifier')
    require(not args.execute or args.plan_sha256 and re.fullmatch('[a-f0-9]{64}', args.plan_sha256), 'Execution requires the reviewed plan checksum')
    os.umask(0o077)
    helper = load_helper()
    output = REPORTS / ('2025-prune-' + args.run)
    # Serialize with both audits and any other run of this tool.
    with open('/run/lock/homelab-2025-audit.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest_sha = preflight(helper)
        if args.prepare:
            prepare(helper, output, manifest_sha)
        else:
            execute(helper, output, args.plan_sha256, manifest_sha)


if __name__ == '__main__':
    main()
