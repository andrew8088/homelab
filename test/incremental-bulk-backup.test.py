#!/usr/bin/env python3
"""Linux integration fixtures: content, metadata, cache, and history isolation."""
import importlib.util
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

script = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / 'scripts/incremental-bulk-backup.py'
sys.path.insert(0, str(script.parent))
spec = importlib.util.spec_from_file_location('incremental', script)
bulk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bulk)
sys.argv = sys.argv[:1]
fs = bulk.fs


@unittest.skipUnless(sys.platform == 'linux', 'Linux filesystem backup tests')
class Incremental(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.source, self.destination, self.state = root / 'source', root / 'backup', root / 'state'
        for p in [self.source, self.destination, self.state]:
            p.mkdir()
        for name in bulk.NAMES:
            (self.source / name).mkdir()
        (self.source / 'files/document').write_bytes(b'document')
        os.link(self.source / 'files/document', self.source / 'files/linked-document')
        (self.source / 'files/.hidden').write_bytes(b'hidden')
        (self.source / 'files/other').write_bytes(b'same')
        (self.source / 'files/other2').write_bytes(b'same')
        (self.source / 'files/link').symlink_to('/outside/not/read')
        self.first = self.snapshot('20261208T140000Z')
        self.first.execute()
        self.previous = bulk.load_snapshot(self.first.final)

    def tearDown(self):
        self.temp.cleanup()

    def snapshot(self, run='20261208T150000Z'):
        return bulk.Snapshot(run, self.source, self.destination, self.state,
                             getattr(self, 'previous', None), reserve=0)

    def test_unchanged_files_share_inodes_and_require_no_new_copy(self):
        before = {p:r['metadata'] for p,r in fs.scan(self.first.final / 'data', bulk.NAMES).items()}
        s = self.snapshot();result = s.execute()
        self.assertEqual(result['copied_files'], 0)
        self.assertEqual(result['linked_files'], 5)
        self.assertEqual(result['verification']['fresh_destination_read_bytes'], 0)
        for path in ['files/document','files/linked-document','files/.hidden','files/other','files/other2']:
            self.assertEqual((self.first.final/'data'/path).stat().st_ino,(s.final/'data'/path).stat().st_ino)
        self.assertEqual(before,{p:r['metadata'] for p,r in fs.scan(self.first.final/'data',bulk.NAMES).items()})

    def test_directory_move_hashes_only_moved_inode_groups(self):
        directory = self.source / 'files/before'
        directory.mkdir()
        for name in ['document', 'linked-document']:
            (self.source / 'files' / name).rename(directory / name)
        baseline = self.snapshot()
        baseline.execute()
        self.previous = bulk.load_snapshot(baseline.final)
        directory.rename(self.source / 'files/after')
        snapshot = self.snapshot('20261208T160000Z')
        result = snapshot.execute()
        self.assertEqual(result['copied_bytes'], 0)
        self.assertEqual(result['source_bytes_hashed'], len(b'document'))
        old = baseline.final / 'data/files/before/document'
        for name in ['document', 'linked-document']:
            self.assertTrue((snapshot.final / 'data/files/after' / name).samefile(old))
        self.assertFalse((snapshot.final / 'data/files/before').exists())

    def test_moved_file_with_changed_bytes_gets_independent_copy(self):
        old = self.source / 'files/other'
        before = old.stat()
        new = old.rename(self.source / 'files/moved')
        new.write_bytes(b'diff')
        os.utime(new, ns=(before.st_atime_ns, before.st_mtime_ns))
        snapshot = self.snapshot()
        result = snapshot.execute()
        self.assertEqual(result['copied_bytes'], 4)
        self.assertEqual(result['source_bytes_hashed'], 4)
        self.assertEqual((snapshot.final / 'data/files/moved').read_bytes(), b'diff')
        self.assertEqual((self.first.final / 'data/files/other').read_bytes(), b'same')

    def test_ctime_only_requires_matching_content(self):
        unchanged = self.source / 'files/document'
        os.chmod(unchanged, unchanged.stat().st_mode)
        changed = self.source / 'files/other'
        before = changed.stat()
        changed.write_bytes(b'diff')
        os.utime(changed, ns=(before.st_atime_ns, before.st_mtime_ns))
        snapshot = self.snapshot()
        result = snapshot.execute()
        self.assertEqual(result['copied_files'], 1)
        self.assertEqual(result['source_bytes_hashed'], 12)
        self.assertEqual((snapshot.final / 'data/files/other').read_bytes(), b'diff')
        self.assertEqual((self.first.final / 'data/files/other').read_bytes(), b'same')
        self.assertTrue((snapshot.final / 'data/files/document').samefile(self.first.final / 'data/files/document'))

    def test_changed_content_is_independent_and_old_copy_is_preserved(self):
        (self.source/'files/document').write_bytes(b'new data')
        s=self.snapshot();s.execute()
        self.assertEqual((s.final/'data/files/document').read_bytes(),b'new data')
        self.assertEqual((self.first.final/'data/files/document').read_bytes(),b'document')
        self.assertNotEqual((s.final/'data/files/document').stat().st_ino,(self.first.final/'data/files/document').stat().st_ino)
        self.assertEqual((s.final/'data/files/document').stat().st_ino,(s.final/'data/files/linked-document').stat().st_ino)

    def test_metadata_only_change_never_updates_old_shared_file(self):
        old_mode=(self.first.final/'data/files/document').stat().st_mode
        os.chmod(self.source/'files/document',0o600)
        os.setxattr(self.source/'files/document','user.test',b'new attribute')
        s=self.snapshot();s.execute()
        self.assertEqual((self.first.final/'data/files/document').stat().st_mode,old_mode)
        self.assertNotIn('user.test',os.listxattr(self.first.final/'data/files/document'))
        self.assertEqual(os.getxattr(s.final/'data/files/document','user.test'),b'new attribute')

    def test_deleted_source_paths_remain_in_old_snapshot_only(self):
        (self.source/'files/linked-document').unlink()
        (self.source/'files/document').unlink()
        s=self.snapshot();s.execute()
        self.assertFalse((s.final/'data/files/document').exists())
        self.assertTrue((self.first.final/'data/files/document').exists())

    def test_source_inode_split_is_preserved(self):
        p=self.source/'files/linked-document';p.unlink();shutil.copy2(self.source/'files/document',p)
        s=self.snapshot();s.execute()
        self.assertNotEqual((s.final/'data/files/document').stat().st_ino,(s.final/'data/files/linked-document').stat().st_ino)

    def test_source_inode_merge_is_preserved(self):
        (self.source/'files/other2').unlink();os.link(self.source/'files/other',self.source/'files/other2')
        s=self.snapshot();s.execute()
        self.assertEqual((s.final/'data/files/other').stat().st_ino,(s.final/'data/files/other2').stat().st_ino)
        self.assertNotEqual((self.first.final/'data/files/other').stat().st_ino,(self.first.final/'data/files/other2').stat().st_ino)

    def test_old_same_size_same_mtime_corruption_is_rejected(self):
        p=self.first.final/'data/files/document';st=p.stat();p.write_bytes(b'corrupt!');os.utime(p,ns=(st.st_atime_ns,st.st_mtime_ns))
        s=self.snapshot()
        with self.assertRaisesRegex(RuntimeError,'content differs'):
            s.execute()
        self.assertFalse(s.final.exists())

    def test_new_copy_corruption_is_rejected(self):
        (self.source/'files/document').write_bytes(b'new data')
        s=self.snapshot();original=s.build
        def corrupt():
            original();p=s.data/'files/document';st=p.stat();p.write_bytes(b'corrupt!');os.utime(p,ns=(st.st_atime_ns,st.st_mtime_ns))
        s.build=corrupt
        with self.assertRaisesRegex(RuntimeError,'content mismatch'):
            s.execute()
        self.assertFalse(s.final.exists())

    def test_source_change_after_build_prevents_publication(self):
        s=self.snapshot();original=s.build
        def change():
            original();(self.source/'files/new').write_bytes(b'new upload')
        s.build=change
        with self.assertRaises(fs.Changed):s.execute()
        self.assertFalse(s.final.exists())

    def test_sparse_files_are_preserved(self):
        with (self.source/'files/sparse').open('wb') as stream:stream.truncate(16*2**20)
        s=self.snapshot();s.execute()
        p=s.final/'data/files/sparse'
        self.assertEqual(p.stat().st_size,16*2**20)
        self.assertLess(p.stat().st_blocks*512,2**20)

    def test_symlink_ancestors_are_refused(self):
        (self.source/'audiobooks').rmdir();(self.source/'audiobooks').symlink_to(self.source/'files',target_is_directory=True)
        with self.assertRaises(OSError):self.snapshot().execute()

    def test_existing_snapshot_cannot_be_overwritten(self):
        with self.assertRaisesRegex(RuntimeError,'overwrite'):
            self.snapshot('20261208T140000Z').execute()

    def test_existing_incomplete_progress_is_preserved(self):
        snapshot = self.snapshot()
        snapshot.partial.mkdir()
        progress = snapshot.partial / 'progress.json'
        progress.write_text('original evidence')
        with self.assertRaisesRegex(RuntimeError, 'overwrite'):
            snapshot.execute()
        self.assertEqual(progress.read_text(), 'original evidence')

    def test_run_identifier_cannot_escape_destination(self):
        with self.assertRaises(RuntimeError):self.snapshot('../elsewhere')

    def test_space_guard_prevents_copy(self):
        s=self.snapshot();s.reserve=2**63
        with self.assertRaisesRegex(RuntimeError,'Insufficient space'):s.execute()
        self.assertFalse(s.final.exists())

    def test_existing_manual_verification_cache_can_seed_new_registry(self):
        for p in self.state.glob('integrity.sqlite*'):p.unlink()
        s=self.snapshot();result=s.execute()
        self.assertEqual(result['copied_files'],0)
        self.assertEqual(result['linked_files'],5)

    def test_pruning_old_snapshot_advances_valid_shared_inode_proofs(self):
        second=self.snapshot();second.execute()
        registry=fs.Integrity(self.state/'integrity.sqlite')
        fs.discard_tree(self.first.final,self.destination,registry)
        with fs.regular(second.final/'data','files/document') as (fd,parent,name):
            sig,md=fs.inspect(fd,parent,name)
            expected=bulk.load_snapshot(second.final)['manifest']['files/document']['sha256']
            self.assertTrue(registry.known(sig,md,expected))
        registry.close()
        self.previous=bulk.load_snapshot(second.final)
        third=self.snapshot('20261208T160000Z');self.assertEqual(third.execute()['copied_files'],0)

    def test_cleanup_does_not_launder_corrupt_shared_inode_proofs(self):
        second=self.snapshot();second.execute()
        p=second.final/'data/files/document';st=p.stat();p.write_bytes(b'corrupt!');os.utime(p,ns=(st.st_atime_ns,st.st_mtime_ns))
        registry=fs.Integrity(self.state/'integrity.sqlite')
        fs.discard_tree(self.first.final,self.destination,registry)
        with fs.regular(second.final/'data','files/document') as (fd,parent,name):
            self.assertIsNone(registry.get(fs.signature(os.fstat(fd))))
        registry.close()
        self.previous=bulk.load_snapshot(second.final)
        with self.assertRaisesRegex(RuntimeError,'content differs'):
            self.snapshot('20261208T160000Z').execute()

    def test_cleanup_refuses_wrong_parent(self):
        registry=fs.Integrity(self.state/'integrity.sqlite')
        try:
            with self.assertRaises(RuntimeError):fs.discard_tree(self.first.final,self.source,registry)
        finally:registry.close()
        self.assertTrue(self.first.final.exists())

    def test_vault_reuses_verified_contents_after_backup_link_counts_change(self):
        vault=self.destination.parent/'vault';vault_state=self.destination.parent/'vault-state';vault.mkdir();vault_state.mkdir()
        registry=fs.Integrity(self.state/'integrity.sqlite')
        try:
            copy=bulk.Snapshot('20261208T140000Z',self.first.final/'data',vault,vault_state,
                               trusted_source=self.previous,source_integrity=registry,reserve=0)
            copy.execute()
        finally:registry.close()
        second=self.snapshot();second.execute()
        registry=fs.Integrity(self.state/'integrity.sqlite')
        try:
            copy2=bulk.Snapshot('20261208T150000Z',second.final/'data',vault,vault_state,
                                bulk.load_snapshot(copy.final),bulk.load_snapshot(second.final),registry,reserve=0)
            result=copy2.execute();self.assertEqual(result['copied_files'],0);self.assertEqual(result['linked_files'],5)
            self.assertNotEqual((copy2.final/'data/files/document').stat().st_ino,(second.final/'data/files/document').stat().st_ino)
        finally:registry.close()

    def interrupted_vault_seed(self):
        vault = self.destination.parent / 'vault'
        vault_state = self.destination.parent / 'vault-state'
        vault.mkdir()
        vault_state.mkdir()
        registry = fs.Integrity(self.state / 'integrity.sqlite')
        self.addCleanup(registry.close)
        interrupted = bulk.Snapshot('20261208T160000Z', self.first.final / 'data', vault, vault_state,
                                    trusted_source=self.previous, source_integrity=registry, reserve=0)
        interrupted.initialize()
        for paths in interrupted.groups:
            if any(name in paths for name in ['files/document', 'files/other']):
                interrupted.copy_group(paths)
        (interrupted.data / 'files/other').write_bytes(b's')
        interrupted.progress('failed')
        interrupted.integrity.close()
        retry = bulk.Snapshot('20261208T160100Z', self.first.final / 'data', vault, vault_state,
                              trusted_source=self.previous, source_integrity=registry, reserve=0,
                              reuse_incomplete=interrupted.run)
        return interrupted, retry

    def test_vault_retry_reuses_complete_files_and_reads_every_distinct_inode(self):
        interrupted, retry = self.interrupted_vault_seed()
        result = retry.execute()
        self.assertEqual(result['reused_incomplete_files'], 2)
        self.assertEqual(result['reused_incomplete_bytes'], len(b'document'))
        self.assertEqual(result['copied_files'], 3)
        self.assertEqual(result['verification']['fresh_destination_read_inodes'], 4)
        self.assertEqual(result['verification']['fresh_destination_read_bytes'], len(b'documenthiddensamesame'))
        self.assertEqual((retry.final / 'data/files/document').stat().st_ino,
                         (interrupted.data / 'files/document').stat().st_ino)
        self.assertEqual((retry.final / 'data/files/other').read_bytes(), b'same')
        self.assertEqual((interrupted.data / 'files/other').read_bytes(), b's')
        self.assertFalse((interrupted.partial / 'COMPLETE.json').exists())

    def test_vault_retry_rejects_corruption_even_with_matching_metadata(self):
        interrupted, retry = self.interrupted_vault_seed()
        candidate = interrupted.data / 'files/document'
        before = candidate.stat()
        candidate.write_bytes(b'corrupt!')
        os.utime(candidate, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaisesRegex(RuntimeError, 'content mismatch'):
            retry.execute()
        self.assertFalse(retry.final.exists())

    def test_vault_retry_rejects_a_failed_tree_from_a_different_source(self):
        interrupted, retry = self.interrupted_vault_seed()
        interrupted.progress('failed', sources=['different'])
        with self.assertRaisesRegex(RuntimeError, 'different source'):
            retry.execute()
        self.assertFalse(retry.final.exists())


unittest.main(buffer=True)
