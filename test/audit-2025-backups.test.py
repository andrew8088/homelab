#!/usr/bin/env python3
"""Exercise audit coverage, renamed content, hard links, and reference corruption."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('audit', Path(__file__).resolve().parents[1] / 'scripts/audit-2025-backups.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.backup = Path(self.temp.name)
        self.reference = self.backup / 'reference'
        self.reports = self.backup / 'reports'
        self.reference.mkdir()
        self.reports.mkdir()
        (self.reference / 'data/files').mkdir(parents=True)
        self.old = [self.backup / n for n in m.OLD_NAMES]
        for p in self.old:
            p.mkdir()
        self.same = self.old[0] / 'old-name.txt'
        self.same.write_bytes(b'abcde')
        os.link(self.same, self.old[1] / 'another-name.txt')
        (self.old[0] / 'different-same-size.txt').write_bytes(b'vwxyz')
        (self.old[0] / 'size-not-present.txt').write_bytes(b'not the same size')
        (self.old[0] / 'empty.txt').write_bytes(b'')
        (self.old[0] / 'outside').symlink_to('/must/not/be/read')
        (self.reference / 'data/files/renamed.txt').write_bytes(b'abcde')
        (self.reference / 'data/files/empty.txt').write_bytes(b'')
        self.same.chmod(0o600)
        (self.reference / 'data/files/renamed.txt').chmod(0o644)
        manifest = self.reference / 'file-manifest.jsonl'
        rows = []
        for p in sorted((self.reference / 'data').rglob('*')):
            if p.is_file():
                fd = os.open(p, os.O_RDONLY)
                try:
                    meta = m.file_metadata(fd)
                finally:
                    os.close(fd)
                rows.append({'path': str(p.relative_to(self.reference / 'data')), **meta,
                             'sha256': hashlib.sha256(p.read_bytes()).hexdigest()})
        manifest.write_text(''.join(json.dumps(r) + '\n' for r in rows))
        completion = {'passed': True, 'phase': 'complete', 'verification': {
            'files': 2, 'bytes': 5, 'entries': 2,
            'manifest_sha256': hashlib.sha256(manifest.read_bytes()).hexdigest()}}
        (self.reference / 'COMPLETE.json').write_text(json.dumps(completion))
        self.patches = [patch.object(m, 'BACKUP', self.backup),
                        patch.object(m, 'REFERENCE', self.reference),
                        patch.object(m, 'REPORTS', self.reports),
                        patch.object(os, 'geteuid', return_value=0),
                        patch.object(os.path, 'ismount', return_value=True),
                        patch.object(m.subprocess, 'check_output', return_value=m.BACKUP_UUID)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def run_audit(self):
        audit = m.Audit('20261208T040000Z')
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                audit.execute(False)
            result = json.loads((audit.output / 'COMPLETE.json').read_text())
            rows = [json.loads(l) for l in (audit.output / 'matches.jsonl').read_text().splitlines()]
            return result, rows
        finally:
            if audit.db:
                audit.db.close()

    def test_all_hardlink_paths_and_renamed_matches_are_reported(self):
        result, rows = self.run_audit()
        self.assertTrue(result['passed'])
        self.assertEqual(result['regular_file_paths'], 5)
        self.assertEqual(result['unique_2025_inodes'], 4)
        self.assertEqual(result['matched_paths'], 3)
        self.assertEqual(result['matched_unique_inodes'], 2)
        self.assertEqual(result['unmatched_paths'], 2)
        self.assertEqual(result['unresolved_paths'], 0)
        self.assertEqual(result['inventory']['symlink'], 1)
        self.assertEqual(sum(r['size_bytes'] == 5 for r in rows), 2)
        self.assertTrue(all(not r['metadata_identical'] for r in rows if r['size_bytes'] == 5))
        self.assertTrue(all('outside' not in r['backup_path'] for r in rows))

    def test_stale_reference_hash_never_creates_false_match(self):
        p = self.reference / 'data/files/renamed.txt'
        before = p.stat()
        p.write_bytes(b'XXXXX')
        os.utime(p, ns=(before.st_atime_ns, before.st_mtime_ns))
        result, rows = self.run_audit()
        self.assertFalse(result['passed'])
        self.assertEqual(result['matched_paths'], 1)
        self.assertEqual(result['unresolved_paths'], 2)
        self.assertTrue(all(r['size_bytes'] == 0 for r in rows))

    def test_changed_old_file_is_rejected(self):
        expected = m.signature(self.same.stat())
        self.same.write_bytes(b'other')
        with self.assertRaisesRegex(RuntimeError, 'changed since inventory'):
            m.inspect_file(self.old[0], 'old-name.txt', expected, True)

    def test_symlink_ancestor_is_never_followed(self):
        external = self.backup / 'external'
        external.mkdir()
        (external / 'target').write_bytes(b'abcde')
        (self.old[0] / 'linked-directory').symlink_to(external, target_is_directory=True)
        with self.assertRaises(OSError):
            m.inspect_file(self.old[0], 'linked-directory/target', hash_contents=True)


if __name__ == '__main__':
    unittest.main()
