#!/usr/bin/env python3
"""Linux fixtures: preserve preview trees while deleting all explicit siblings."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import sys


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scripts = Path(__file__).resolve().parents[1] / 'scripts'
tool = load('cleanup_tool', sys.argv[1] if len(sys.argv) > 1 else scripts / 'finish-2025-backup-cleanup.py')
helper = load('audit_helper', sys.argv[2] if len(sys.argv) > 2 else scripts / 'audit-2025-backups.py')
sys.argv = sys.argv[:1]


class Cleanup(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        tool.BACKUP = self.base
        tool.ROOTS = (self.base / 'old-a', self.base / 'old-b')
        self.reference = {'complete_sha256': 'fixture-complete', 'manifest_sha256': 'fixture-manifest'}
        tool.preflight = lambda helper: self.reference
        for root in tool.ROOTS:
            (root / tool.KEEP / 'a/b').mkdir(parents=True)
            (root / 'junk/deep').mkdir(parents=True)
            (root / 'junk/deep/discard').write_bytes(b'old app state')
            (root / (tool.KEEP + '-old')).mkdir()
            (root / (tool.KEEP + '-old') / 'discard').write_bytes(b'not protected')
        first, second = tool.ROOTS
        (first / tool.KEEP / 'a/b/photo.jpg').write_bytes(b'irreplaceable preview bytes')
        os.link(first / tool.KEEP / 'a/b/photo.jpg', second / tool.KEEP / 'a/b/photo.jpg')
        (first / 'shared').write_bytes(b'discard this shared inode')
        os.link(first / 'shared', second / 'shared')
        (self.base / 'outside').write_bytes(b'outside stays')
        (first / 'outside-link').symlink_to(self.base / 'outside')
        self.output = self.base / 'report'

    def tearDown(self):
        self.temp.cleanup()

    def prepare(self):
        with contextlib.redirect_stdout(io.StringIO()):
            tool.prepare(helper, self.output, self.reference)
        return json.loads((self.output / 'PREPARED.json').read_text())['plan_sha256']

    def execute(self, sha):
        with contextlib.redirect_stdout(io.StringIO()):
            tool.execute(helper, self.output, sha, self.reference)

    def test_preserves_exact_preview_trees_and_deletes_all_siblings(self):
        before = tool.inventory(helper)
        sha = self.prepare()
        self.execute(sha)
        after = tool.inventory(helper)
        self.assertEqual(set(after), {key for key, row in before.items() if row['role'] != 'delete'})
        for key, row in before.items():
            if row['role'] == 'keep':
                self.assertEqual(after[key], row)
        self.assertEqual((self.base / 'outside').read_bytes(), b'outside stays')
        receipt = json.loads((self.output / 'COMPLETE.json').read_text())
        self.assertTrue(receipt['passed'])
        self.assertTrue(receipt['protected_sha256_and_metadata_unchanged'])
        self.assertEqual(receipt['deleted_files'], 6)
        self.assertEqual(receipt['deleted_symlinks'], 1)
        self.assertEqual(receipt['protected_counts']['file'], 2)

    def test_prefix_matching_is_exact(self):
        self.assertEqual(tool.role(tool.KEEP), 'keep')
        self.assertEqual(tool.role(tool.KEEP + '/file'), 'keep')
        self.assertEqual(tool.role(tool.KEEP + '-old'), 'delete')
        self.assertEqual(tool.role(str(Path(tool.KEEP).parent)), 'ancestor')
        self.assertEqual(tool.role('.'), 'ancestor')

    def test_changed_preview_blocks_all_deletions(self):
        sha = self.prepare()
        (tool.ROOTS[0] / tool.KEEP / 'a/b/photo.jpg').write_bytes(b'changed')
        with self.assertRaises(RuntimeError):
            self.execute(sha)
        self.assertTrue((tool.ROOTS[0] / 'shared').exists())
        self.assertFalse((self.output / 'deletions.jsonl').exists())

    def test_unexpected_new_file_blocks_all_deletions(self):
        sha = self.prepare()
        (tool.ROOTS[0] / 'new-file').write_bytes(b'unreviewed')
        with self.assertRaises(RuntimeError):
            self.execute(sha)
        self.assertTrue((tool.ROOTS[0] / 'shared').exists())

    def test_external_hard_link_refused(self):
        os.link(tool.ROOTS[0] / 'shared', self.base / 'outside-hardlink')
        with self.assertRaises(RuntimeError):
            self.prepare()
        self.assertFalse(self.output.exists())

    def test_protected_alias_outside_preview_refused(self):
        os.link(tool.ROOTS[0] / tool.KEEP / 'a/b/photo.jpg', tool.ROOTS[0] / 'bad-alias')
        with self.assertRaises(RuntimeError):
            self.prepare()
        self.assertFalse(self.output.exists())

    def test_symlink_ancestor_refused(self):
        sha = self.prepare()
        parent = tool.ROOTS[0] / 'k3s-storage'
        parent.rename(self.base / 'moved-k3s')
        parent.symlink_to(self.base / 'moved-k3s', target_is_directory=True)
        with self.assertRaises(RuntimeError):
            self.execute(sha)
        self.assertTrue((tool.ROOTS[0] / 'shared').exists())

    def test_tampered_plan_refused(self):
        sha = self.prepare()
        with (self.output / 'plan.jsonl').open('a') as stream:
            stream.write('{}\n')
        with self.assertRaises(RuntimeError):
            self.execute(sha)
        self.assertTrue((tool.ROOTS[0] / 'shared').exists())

    def test_delete_boundary_refuses_forged_protected_row(self):
        rows = tool.inventory(helper)
        row = dict(rows[(0, tool.KEEP + '/a/b/photo.jpg')], role='delete')
        with contextlib.ExitStack() as stack:
            with self.assertRaises(RuntimeError):
                tool.remove_entry(helper, row, rows, {}, {}, stack)
        self.assertTrue((tool.ROOTS[0] / tool.KEEP / 'a/b/photo.jpg').exists())

    def test_directory_batches_never_cross_depths(self):
        rows = [{'kind': 'directory', 'path': 'a/b/c'}, {'kind': 'directory', 'path': 'd/e/f'}, {'kind': 'directory', 'path': 'a/b'}, {'kind': 'directory', 'path': 'a'}]
        batches = list(tool.entry_batches(rows))
        self.assertEqual([end for end, batch in batches], [2, 3, 4])
        self.assertEqual([len(batch) for end, batch in batches], [2, 1, 1])


unittest.main()
