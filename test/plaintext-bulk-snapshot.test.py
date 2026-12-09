#!/usr/bin/env python3
"""Verification must reject silent corruption and metadata drift before publication."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('bulk', Path(__file__).resolve().parents[1] / 'scripts/plaintext-bulk-snapshot.py')
bulk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bulk)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.source = root / 'source'
        self.destination = root / 'backup'
        self.source.mkdir()
        self.destination.mkdir()
        for name in bulk.NAMES:
            (self.source / name).mkdir()
        (self.source / 'files/.hidden').write_bytes(b'original')
        (self.source / 'files/doc.txt').write_bytes(b'document')
        os.link(self.source / 'files/doc.txt', self.source / 'files/hardlink.txt')
        (self.source / 'files/outside-link').symlink_to('/must/not/be/read')
        self.patches = [patch.object(bulk, 'SOURCE', self.source), patch.object(bulk, 'DESTINATION', self.destination)]
        if not hasattr(os, 'listxattr'):
            self.patches.append(patch.object(os, 'listxattr', return_value=[], create=True))
        for p in self.patches:
            p.start()
        self.snapshot = bulk.Snapshot('20261207T160000Z')
        self.snapshot.partial.mkdir()
        self.snapshot.data.mkdir()
        inode_copies = {}
        def copy(source, destination):
            inode = Path(source).stat().st_ino
            if inode in inode_copies:
                os.link(inode_copies[inode], destination)
                return destination
            result = shutil.copy2(source, destination)
            inode_copies[inode] = destination
            return result
        for name in bulk.NAMES:
            shutil.copytree(self.source / name, self.snapshot.data / name, symlinks=True, copy_function=copy)
        self.snapshot.check_space = lambda: None

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.temporary.cleanup()

    def test_verifies_hidden_files_links_and_manifest(self):
        result = self.snapshot.verify()
        self.assertEqual(result['files'], 3)
        rows = [json.loads(line) for line in (self.snapshot.partial / 'file-manifest.jsonl').read_text().splitlines()]
        self.assertTrue(any(r['path'] == 'files/.hidden' and r['sha256'] for r in rows))
        self.assertTrue(any(r.get('target') == '/must/not/be/read' for r in rows))
        self.assertFalse(self.snapshot.final.exists())
        self.assertFalse((self.snapshot.partial / 'COMPLETE.json').exists())

    def test_same_size_and_timestamp_corruption_is_rejected(self):
        target = self.snapshot.data / 'files/.hidden'
        before = target.stat()
        target.write_bytes(b'corrupt!')
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaisesRegex(RuntimeError, 'checksum mismatch'):
            self.snapshot.verify()
        self.assertFalse(self.snapshot.final.exists())

    def test_permission_drift_is_rejected(self):
        (self.snapshot.data / 'files/.hidden').chmod(0o600)
        with self.assertRaises(bulk.SourceChanged):
            self.snapshot.verify()

    def test_resume_cache_does_not_hide_later_corruption(self):
        self.snapshot.verify()
        target = self.snapshot.data / 'files/.hidden'
        before = target.stat()
        target.write_bytes(b'corrupt!')
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaisesRegex(RuntimeError, 'checksum mismatch'):
            self.snapshot.verify()

    @unittest.skipUnless(hasattr(os, 'setxattr'), 'Linux xattr support required')
    def test_extended_attribute_drift_is_rejected(self):
        os.setxattr(self.source / 'files/.hidden', 'user.backup-test', b'original')
        os.setxattr(self.snapshot.data / 'files/.hidden', 'user.backup-test', b'changed')
        with self.assertRaises(bulk.SourceChanged):
            self.snapshot.verify()


if __name__ == '__main__':
    unittest.main()
