#!/usr/bin/env python3
"""Linux fixture tests for the explicit two-path unlink boundary."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scripts = Path(__file__).resolve().parents[1] / 'scripts'
tool = load('prune_tool', sys.argv[1] if len(sys.argv) > 1 else scripts / 'prune-verified-2025-files.py')
helper = load('audit_tool', sys.argv[2] if len(sys.argv) > 2 else scripts / 'audit-2025-backups.py')
sys.argv = sys.argv[:1]


class SafeUnlink(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        tool.BACKUP = self.base
        tool.ROOTS = (self.base / 'old-a', self.base / 'old-b')
        tool.REFERENCE = self.base / 'recent'
        tool.AUDIT = self.base / 'audit'
        for root in [*tool.ROOTS, tool.REFERENCE / 'data', tool.AUDIT]:
            root.mkdir(parents=True)
        for root in tool.ROOTS:
            (root / 'folder').mkdir()
            (root / 'untouched').write_bytes(b'keep')
        a = tool.ROOTS[0] / 'folder/file'
        a.write_bytes(b'approved contents')
        os.link(a, tool.ROOTS[1] / 'folder/file')
        (tool.REFERENCE / 'data/match').write_bytes(a.read_bytes())
        self.group = {'relative': 'folder/file', 'size': a.stat().st_size,
                      'sha256': hashlib.sha256(a.read_bytes()).hexdigest(),
                      'old': [helper.inspect_file(root, 'folder/file') for root in tool.ROOTS],
                      'reference': {'relative': 'match', **helper.inspect_file(tool.REFERENCE / 'data', 'match')}}

    def tearDown(self):
        self.temp.cleanup()

    def delete(self):
        with (self.base / 'journal').open('x') as journal:
            tool.delete_pair(helper, self.group, journal)

    def assert_pair_present(self):
        for root in tool.ROOTS:
            self.assertTrue((root / 'folder/file').is_file())

    def test_only_exact_two_entries_deleted(self):
        tool.check_group(helper, self.group)
        self.delete()
        for root in tool.ROOTS:
            self.assertFalse((root / 'folder/file').exists())
            self.assertTrue((root / 'folder').is_dir())
            self.assertEqual((root / 'untouched').read_bytes(), b'keep')
        self.assertEqual((tool.REFERENCE / 'data/match').read_bytes(), b'approved contents')
        records = [json.loads(line) for line in (self.base / 'journal').read_text().splitlines()]
        self.assertEqual([r['event'] for r in records], ['intent', 'deleted', 'deleted'])
        self.assertEqual({r['path'] for r in records if r['event'] == 'deleted'},
                         {str(root / 'folder/file') for root in tool.ROOTS})

    def test_changed_old_contents_rejected(self):
        (tool.ROOTS[0] / 'folder/file').write_bytes(b'changed contents!')
        with self.assertRaises(RuntimeError):
            self.delete()
        self.assert_pair_present()

    def test_changed_reference_rejected_even_with_restored_mtime(self):
        path = tool.REFERENCE / 'data/match'
        before = path.stat()
        path.write_bytes(b'x' * before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(RuntimeError):
            self.delete()
        self.assert_pair_present()

    def test_extra_hard_link_rejected(self):
        os.link(tool.ROOTS[0] / 'folder/file', self.base / 'outside-link')
        with self.assertRaises(RuntimeError):
            self.delete()
        self.assert_pair_present()
        self.assertEqual((self.base / 'outside-link').read_bytes(), b'approved contents')

    def test_symlink_ancestor_never_followed(self):
        old_folder = tool.ROOTS[0] / 'folder'
        old_folder.rename(self.base / 'outside-folder')
        old_folder.symlink_to(self.base / 'outside-folder', target_is_directory=True)
        with self.assertRaises(OSError):
            self.delete()
        self.assertEqual((self.base / 'outside-folder/file').read_bytes(), b'approved contents')
        self.assertTrue((tool.ROOTS[1] / 'folder/file').exists())

    def test_final_symlink_never_followed(self):
        path = tool.ROOTS[0] / 'folder/file'
        path.unlink()
        path.symlink_to(tool.REFERENCE / 'data/match')
        with self.assertRaises(OSError):
            self.delete()
        self.assertTrue(path.is_symlink())
        self.assertEqual((tool.REFERENCE / 'data/match').read_bytes(), b'approved contents')

    def test_traversal_refused(self):
        self.group['relative'] = '../outside'
        with self.assertRaises(RuntimeError):
            self.delete()
        self.assert_pair_present()

    def baseline(self):
        result = {}
        for root in tool.ROOTS:
            for path in [root, *root.rglob('*')]:
                s = path.lstat()
                kind = 'directory' if stat.S_ISDIR(s.st_mode) else 'file'
                metadata = helper.inspect_file(root, str(path.relative_to(root)))['metadata'] if kind == 'file' else {}
                result[str(path)] = {'path': str(path), 'kind': kind, 'signature': helper.signature(s), 'metadata': metadata}
        return result

    def test_final_inventory_accepts_only_selected_removals(self):
        baseline = self.baseline()
        tool.check_tree(helper, baseline, set())
        self.delete()
        deleted = {str(root / 'folder/file') for root in tool.ROOTS}
        tool.check_tree(helper, baseline, deleted)
        (tool.ROOTS[0] / 'untouched').unlink()
        with self.assertRaises(RuntimeError):
            tool.check_tree(helper, baseline, deleted)

    def test_preparation_excludes_single_backup_match(self):
        single = tool.ROOTS[0] / 'single'
        single.write_bytes(b'only in first backup')
        (tool.REFERENCE / 'data/single').write_bytes(single.read_bytes())
        baseline = self.baseline()
        db = sqlite3.connect(tool.AUDIT / 'audit.sqlite')
        db.executescript('CREATE TABLE entries(path TEXT,kind TEXT,signature TEXT,metadata TEXT);'
                        'CREATE TABLE verified_reference(size INTEGER,sha256 TEXT,path TEXT,signature TEXT,metadata TEXT);')
        for row in baseline.values():
            db.execute('INSERT INTO entries VALUES (?,?,?,?)', (row['path'], row['kind'], json.dumps(row['signature']), json.dumps(row['metadata'])))
        matches = []
        for relative, reference, roots in [('folder/file', 'match', tool.ROOTS), ('single', 'single', tool.ROOTS[:1])]:
            r = helper.inspect_file(tool.REFERENCE / 'data', reference, hash_contents=True)
            db.execute('INSERT INTO verified_reference VALUES (?,?,?,?,?)',
                       (r['metadata']['size'], r['sha256'], reference, json.dumps(r['signature']), json.dumps(r['metadata'])))
            for root in roots:
                matches.append({'backup_path': str(root / relative), 'size_bytes': r['metadata']['size'], 'sha256': r['sha256'],
                                'matching_snapshot_path': str(tool.REFERENCE / 'data' / reference), 'contents_identical': True})
        db.commit()
        db.close()
        with (tool.AUDIT / 'matches.jsonl').open('w') as stream:
            for row in matches:
                stream.write(json.dumps(row) + '\n')
        audit = {'passed': True, 'issues': 0, 'unresolved_paths': 0, 'roots': [str(r) for r in tool.ROOTS],
                 'reference': str(tool.REFERENCE), 'reference_manifest_sha256': 'manifest-test', 'matched_paths': 3,
                 'matches_jsonl_sha256': tool.sha_file(tool.AUDIT / 'matches.jsonl')}
        (tool.AUDIT / 'COMPLETE.json').write_text(json.dumps(audit))
        with contextlib.redirect_stdout(io.StringIO()):
            tool.prepare(helper, self.base / 'prepared', 'manifest-test')
        plan = json.loads((self.base / 'prepared/plan.json').read_text())
        self.assertEqual(plan['groups_count'], 1)
        self.assertEqual(plan['paths_to_delete'], 2)
        self.assertEqual(plan['single_backup_matches_excluded'], 1)
        self.assertEqual(plan['groups'][0]['relative'], 'folder/file')
        self.assert_pair_present()
        self.assertTrue(single.exists())


unittest.main()
