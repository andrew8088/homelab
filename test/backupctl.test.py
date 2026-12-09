#!/usr/bin/env python3
"""Safety boundaries for activation, retention and private scratch cleanup."""
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location('ctl', SCRIPTS / 'backupctl.py')
ctl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ctl)


class Safety(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(patch.object(ctl, 'STATE', self.root))
        self.stack.enter_context(patch.object(ctl, 'CONFIG', self.root / 'monitoring.json'))
        self.stack.enter_context(patch.object(ctl, 'LOCAL', self.root / 'local'))
        self.stack.enter_context(patch.object(ctl, 'mount'))

    def tearDown(self):
        self.stack.close()
        self.temp.cleanup()

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def test_missing_gates_block_activation_and_pruning(self):
        with self.assertRaisesRegex(RuntimeError, 'blocked by gates'):
            ctl.require_gates()
        with patch.object(ctl, 'execute') as execute:
            with self.assertRaises(RuntimeError):
                ctl.retention(True)
            execute.assert_not_called()

    def test_passing_gates_alone_do_not_enable_retention(self):
        with patch.object(ctl, 'require_gates'), patch.object(ctl, 'adopt_known_bulk') as adopt:
            with self.assertRaisesRegex(RuntimeError, 'disabled until activation'):
                ctl.retention(True)
            adopt.assert_not_called()

    def test_nightly_completion_survives_maintenance_failure(self):
        run = '20261208T120000Z'
        with contextlib.ExitStack() as stack:
            for name in ['recover', 'app_backup', 'bulk_backup']:
                stack.enter_context(patch.object(ctl, name))
            stack.enter_context(patch.object(ctl, 'ping'))
            write = stack.enter_context(patch.object(ctl, 'write'))
            stack.enter_context(patch.object(ctl, 'cleanup_verified', side_effect=RuntimeError('cleanup stopped')))
            with self.assertRaisesRegex(RuntimeError, 'cleanup stopped'):
                ctl.nightly(run)
            proof_path, proof = write.call_args.args
            self.assertEqual(proof_path, self.root / 'nightly-last-success.json')
            self.assertTrue(proof['passed'])
            self.assertEqual(proof['run'], run)

    def test_all_receipts_still_require_monitoring(self):
        for name in ctl.GATES:
            self.write(self.root / (name + '.json'), {'passed': True})
        with self.assertRaisesRegex(RuntimeError, 'Monitoring configuration'):
            ctl.require_gates()

    def test_failed_gate_does_not_pass(self):
        self.write(self.root / 'clean-vm-rehearsal.json', {'passed': False})
        self.assertFalse(ctl.gates()['clean-vm-rehearsal'])

    @unittest.skipUnless(sys.platform == 'linux', 'Linux durable state checks')
    def test_one_success_cannot_clear_an_unrelated_failed_verification(self):
        ctl.verification_health('verification-backup', False)
        ctl.verification_health('verification-vault', True)
        self.assertFalse(ctl.verification_health('restore', True))
        self.assertFalse(ctl.verification_health(destination='backup'))
        self.assertFalse(ctl.verification_health(destination='vault'))
        ctl.verification_health('verification-backup', True)
        self.assertTrue(ctl.verification_health(destination='backup'))
        self.assertTrue(ctl.verification_health(destination='vault'))

    def test_missing_verification_state_is_allowed_but_failures_hold(self):
        with patch.object(ctl, 'write', side_effect=lambda path, value: self.write(path, value)):
            self.assertTrue(ctl.verification_health())
            ctl.verification_health('verification-backup', False)
            self.assertFalse(ctl.verification_health())
            ctl.verification_health('verification-vault', True)
            self.assertFalse(ctl.verification_health())
            ctl.verification_health('verification-backup', True)
            self.assertTrue(ctl.verification_health())

    def test_legacy_failure_clears_only_after_both_destinations_pass(self):
        with patch.object(ctl, 'write', side_effect=lambda path, value: self.write(path, value)):
            ctl.write(ctl.LOCAL / 'verification-health.json', {'verification': {'passed': False, 'time_utc': 'old'}})
            ctl.verification_health('verification-backup', True)
            self.assertFalse(ctl.verification_health())
            ctl.verification_health('verification-vault', True)
            self.assertTrue(ctl.verification_health())

    def test_activation_gates_require_matching_nightly_and_vault_receipts(self):
        for name in ctl.GATES:
            self.write(self.root / (name + '.json'), {'passed': True})
        self.write(self.root / 'monitoring.json', {})
        run = '20261208T120000Z'
        self.write(self.root / 'nightly-last-success.json', {'passed': True, 'run': run})
        self.write(self.root / 'owned-bulk' / (run + '.json'), {'passed': True, 'run': run})
        self.write(self.root / 'vault-last-success.json', {'passed': True, 'run': run, 'app_run': run})
        self.write(self.root / 'owned-vault-bulk' / (run + '.json'), {'passed': True, 'run': run})
        with patch.object(ctl, 'config', return_value={'checks': {k: 'a' * 36 for k in
                          ['app', 'bulk', 'verification', 'restore', 'vault', 'backup-space']},
                          'onepassword_item': 'recovery'}), \
             patch.object(ctl, 'app_records', side_effect=[{run: {'run': run}}, {run: {'run': run}}]):
            ctl.require_gates()

        with patch.object(ctl, 'config', return_value={'checks': {k: 'a' * 36 for k in
                          ['app', 'bulk', 'verification', 'restore', 'vault', 'backup-space']},
                          'onepassword_item': 'recovery'}), \
             patch.object(ctl, 'app_records', side_effect=[{run: {'run': run}}, {}]):
            with self.assertRaisesRegex(RuntimeError, 'Vault completion'):
                ctl.require_gates()

    def test_legacy_receipts_and_snapshots_never_enter_selection(self):
        self.write(self.root / '20261207T135159Z-backup-verified.json', {'passed': True, 'snapshot_id': 'a' * 64})
        with patch.object(ctl, 'restic') as restic:
            self.assertEqual(ctl.retention()['app_runs'], [])
            restic.assert_not_called()

    def test_forged_app_tag_refused(self):
        self.write(self.root / 'app-backup/20261208T120000Z.json',
                   {'passed': True, 'tag': 'manual-recovery', 'snapshot_id': 'a' * 64})
        with self.assertRaisesRegex(RuntimeError, 'Unexpected app receipt'):
            ctl.app_records()

    def test_invalid_snapshot_id_refused(self):
        self.write(self.root / 'app-backup/20261208T120000Z.json',
                   {'passed': True, 'tag': ctl.TAG, 'snapshot_id': '--all'})
        with self.assertRaisesRegex(RuntimeError, 'snapshot proof'):
            ctl.app_records()

    def test_bulk_ownership_must_match_sealed_manifest(self):
        self.write(self.root / 'owned-bulk/20261208T120000Z.json',
                   {'passed': True, 'manifest_sha256': 'a' * 64})
        with patch.object(ctl.bulk, 'load_snapshot', return_value={'complete': {'verification': {'manifest_sha256': 'b' * 64}}}):
            with self.assertRaisesRegex(RuntimeError, 'ownership proof'):
                ctl.retention()

    @unittest.skipUnless(sys.platform == 'linux', 'Linux durable ownership receipts')
    def test_baseline_only_enters_retention_after_two_verified_replacements(self):
        trial='20261208T144729Z';newer='20261209T120000Z'
        self.write(self.root/'incremental-trial.json',{'passed':True,'completed_run':trial})
        self.write(self.root/'local/verification-health.json', {'restore': {'passed': True},
                   'verification-backup': {'passed': True}, 'verification-vault': {'passed': True}})
        def load(path):
            sha=ctl.KNOWN_BULK.get(path.name,'a'*64)
            return {'complete':{'verification':{'manifest_sha256':sha}}}
        with patch.object(ctl,'require_gates'),patch.object(ctl.bulk,'load_snapshot',side_effect=load):
            ctl.adopt_known_bulk()
            self.assertFalse((self.root/'owned-bulk'/(ctl.BASELINE+'.json')).exists())
            self.write(self.root/'owned-bulk'/(newer+'.json'),{'passed':True,'manifest_sha256':'a'*64})
            ctl.adopt_known_bulk()
            self.assertTrue((self.root/'owned-bulk'/(ctl.BASELINE+'.json')).exists())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux durable ownership receipts')
    def test_expired_known_trial_is_not_readopted(self):
        trial='20261208T144729Z'
        self.write(self.root/'incremental-trial.json',{'passed':True,'completed_run':trial})
        self.write(self.root/'expired/owned-bulk'/(trial+'.json'),{'manifest_sha256':ctl.KNOWN_BULK[trial]})
        self.write(self.root/'local/verification-health.json', {'restore': {'passed': True},
                   'verification-backup': {'passed': True}, 'verification-vault': {'passed': True}})
        with patch.object(ctl,'require_gates'),patch.object(ctl.bulk,'load_snapshot') as load:
            ctl.adopt_known_bulk()
            load.assert_not_called()

    def test_scratch_cannot_be_removed_without_verified_receipt(self):
        with patch.object(ctl.fs, 'discard_tree') as discard:
            with self.assertRaisesRegex(RuntimeError, 'verified app receipt'):
                ctl.cleanup_verified('20261208T120000Z')
            discard.assert_not_called()

    @unittest.skipUnless(sys.platform == 'linux' and os.geteuid() == 0, 'Linux root-owned cache checks')
    def test_image_cache_cleanup_preserves_linked_recent_unknown_and_unverified_files(self):
        import hashlib,os
        cache=self.root/'cache';cache.mkdir()
        paths=[];verified=[]
        for i in range(5):
            p=cache/('images-'+format(i,'064x')+'.tar');p.write_bytes(str(i).encode())
            os.utime(p,ns=((i+1)*10**9,(i+1)*10**9));paths.append(p)
            sha=hashlib.sha256(p.read_bytes()).hexdigest()
            self.write(p.with_suffix('.json'),{'sha256':sha})
            if i!=1:verified.append(sha)
        os.link(paths[0],self.root/'active-capture.tar')
        unknown=cache/'my-unique-file';unknown.write_bytes(b'keep')
        with patch.object(ctl,'ARTIFACTS',cache),patch.object(ctl,'app_records',return_value={'run':{'image_archives':verified}}):
            self.assertEqual(ctl.prune_artifact_cache(),[paths[2].name])
        self.assertTrue(all(p.exists() for i,p in enumerate(paths) if i!=2))
        self.assertEqual(unknown.read_bytes(),b'keep')

    def test_vault_cannot_use_unverified_app_snapshot(self):
        with patch.object(ctl, 'capacity'), patch.object(ctl, 'restic') as restic:
            with self.assertRaisesRegex(RuntimeError, 'No verified'):
                ctl.vault_sync('20261208T120000Z')
            restic.assert_not_called()

    def test_app_lookup_requires_both_automation_and_run_tags(self):
        with patch.object(ctl.recovery, 'STAGING', self.root / 'staging'), \
             patch.object(ctl,'app_progress'),patch.object(ctl,'capacity'),patch.object(ctl.recovery,'preflight'),patch.object(ctl,'restic',return_value='[]') as restic,patch.object(ctl,'supervised_capture',side_effect=RuntimeError('capture boundary')):
            with self.assertRaisesRegex(RuntimeError,'capture boundary'):
                ctl.app_backup('20261208T120000Z')
        restic.assert_called_once_with('backup','snapshots','--json','--tag',ctl.TAG+',run=20261208T120000Z')

    @unittest.skipUnless(sys.platform == 'linux', 'Linux canonical restore paths')
    def test_reused_restore_cannot_supply_its_own_forged_manifest(self):
        run='20261208T120000Z';target=self.root/'private-restore'
        restored=target/str(ctl.recovery.STAGING/run).lstrip('/')
        self.write(restored/'file-manifest.json',{'forged':True})
        def restic(destination,operation,*args,**kwargs):
            return json.dumps({'total_size':0} if operation=='stats' else {'authentic':'manifest'})
        with patch.object(ctl,'capacity'),patch.object(ctl,'restic',side_effect=restic),patch.object(ctl,'app_progress'),patch.object(ctl.recovery,'file_manifest') as manifest:
            with self.assertRaisesRegex(RuntimeError,'differs from sealed snapshot'):
                ctl.verify_app(run,'backup','a'*64,target,reuse=True)
            manifest.assert_not_called()

    @unittest.skipUnless(sys.platform == 'linux', 'Linux backup filesystem checks')
    def test_full_scrub_reads_shared_inodes_once_and_detects_same_size_corruption(self):
        source = self.root / 'source'
        source.mkdir()
        for name in ctl.bulk.NAMES:
            (source / name).mkdir()
        (source / 'files/document').write_bytes(b'original')
        destination = self.root / 'mnt/backup/homelab-bulk'
        state = self.root / 'mnt/backup/homelab-backup-state'
        destination.mkdir(parents=True)
        state.mkdir()
        with contextlib.redirect_stdout(__import__('io').StringIO()):
            first = ctl.bulk.Snapshot('20261208T120000Z', source, destination, state, reserve=0)
            first.execute()
            second = ctl.bulk.Snapshot('20261208T130000Z', source, destination, state,
                                       ctl.bulk.load_snapshot(first.final), reserve=0)
            second.execute()
        real_path = Path
        def relocated(value):
            return self.root / 'mnt' if value == '/mnt' else real_path(value)
        with patch.object(ctl, 'Path', side_effect=relocated), patch.object(ctl, 'restic'):
            ctl.scrub()
            receipt = json.loads((self.root / 'backup-full-scrub.json').read_text())
            self.assertEqual(receipt['unique_files'], 1)
            self.assertEqual(receipt['bytes_read'], 8)
            target = first.final / 'data/files/document'
            before = target.stat()
            target.write_bytes(b'corrupt!')
            __import__('os').utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
            with self.assertRaisesRegex(RuntimeError, 'checksum mismatch'):
                ctl.scrub()


if __name__ == '__main__':
    unittest.main()
