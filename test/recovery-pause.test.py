#!/usr/bin/env python3
"""Availability guards for consistent application backup capture."""
import copy
import importlib.util
import json
import os
import hashlib
import sqlite3
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

script=Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).resolve().parents[1]/'scripts/manual-recovery-backup.py'
spec=importlib.util.spec_from_file_location('recovery',script);recovery=importlib.util.module_from_spec(spec);spec.loader.exec_module(recovery)
sys.argv=sys.argv[:1]


class PauseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();root=Path(self.temp.name)
        self.patches=[patch.object(recovery,'REPORTS',root/'reports'),patch.object(recovery,'JOURNALS',root/'journals'),
                      patch.object(recovery,'RUN_ID','20261208T160000Z'),patch.object(recovery,'reports_available',return_value=True)]
        for p in self.patches:p.start()
        self.dep={'metadata':{'namespace':'lira','name':'lira','uid':'fixture-uid'},'spec':{'replicas':1,'selector':{'matchLabels':{'app':'lira'}},
                  'template':{'spec':{'containers':[{'name':'app','image':'app@sha256:'+'a'*64,'imagePullPolicy':'IfNotPresent'}]}}},'status':{'readyReplicas':1}}
        self.live=copy.deepcopy(self.dep);self.calls=[]
        self.command=patch.object(recovery,'command',side_effect=self.fake_command);self.command.start()

    def tearDown(self):
        self.command.stop()
        for p in reversed(self.patches):p.stop()
        self.temp.cleanup()

    def fake_command(self,args,**kwargs):
        self.calls.append(args)
        if 'get' in args:
            if 'pods' in args:return json.dumps({'items':[]})
            return json.dumps(self.live)
        if 'scale' in args:
            records=json.loads((recovery.JOURNALS/(recovery.RUN_ID+'-paused.json')).read_text())
            self.assertTrue(records)
            self.assertEqual(records[0]['uid'],'fixture-uid')
            self.assertEqual((recovery.JOURNALS/(recovery.RUN_ID+'-paused.json')).stat().st_mode&0o777,0o600)
            self.live['spec']['replicas']=int(next(a.split('=')[1] for a in args if a.startswith('--replicas=')))
        return ''

    def test_pause_and_restore_records_durable_identity(self):
        with recovery.paused([self.dep]):self.assertEqual(self.live['spec']['replicas'],0)
        self.assertEqual(self.live['spec']['replicas'],1)
        self.assertEqual(json.loads((recovery.JOURNALS/(recovery.RUN_ID+'-paused.json')).read_text()),[])
        self.assertEqual(json.loads((recovery.REPORTS/(recovery.RUN_ID+'-paused.json')).read_text()),[])

    @unittest.skipUnless(sys.platform == 'linux', 'Linux ownership/mode semantics')
    def test_capture_copy_preserves_special_mode_bits_and_symlink_mtime(self):
        root=Path(self.temp.name)
        source=root/'source';source.mkdir()
        file=source/'data';file.write_bytes(b'fixture');file.chmod(0o2640)
        os.setxattr(file,'user.fixture',b'value')
        link=source/'link';link.symlink_to('data')
        os.utime(link,ns=(1234567890123456789,1234567890123456789),follow_symlinks=False)
        destination=root/'copy'
        recovery.copy_preserving(source,destination)
        self.assertEqual((destination/'data').stat().st_mode & 0o7777,0o2640)
        self.assertEqual(os.getxattr(destination/'data','user.fixture'),b'value')
        self.assertEqual((destination/'link').lstat().st_mtime_ns,link.lstat().st_mtime_ns)

    def test_sqlite_check_includes_wal_without_mutating_sealed_files(self):
        root=Path(self.temp.name);source=root/'captured.db'
        with sqlite3.connect(source) as db:
            db.execute('PRAGMA journal_mode=WAL');db.execute('CREATE TABLE sample(value)')
            db.execute('INSERT INTO sample VALUES (42)');db.commit()
            def hashes():return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in root.glob('captured.db*')}
            before=hashes()
            with patch.object(recovery,'VERIFY',root):
                self.assertEqual(recovery.sqlite_copy_check(source),{'sample':1})
            self.assertEqual(hashes(),before)

    def test_capture_exception_restores_application(self):
        with self.assertRaisesRegex(ValueError,'copy failed'):
            with recovery.paused([self.dep]):raise ValueError('copy failed')
        self.assertEqual(self.live['spec']['replicas'],1)

    def test_unpinned_main_image_is_rejected_before_scale(self):
        self.dep['spec']['template']['spec']['containers'][0]['image']='app:latest';self.live=copy.deepcopy(self.dep)
        with self.assertRaisesRegex(RuntimeError,'unpinned'):
            with recovery.paused([self.dep]):self.fail('must not enter capture')
        self.assertFalse(any('scale' in a for a in self.calls))

    def test_unpinned_initialization_image_is_rejected(self):
        self.dep['spec']['template']['spec']['initContainers']=[{'name':'init','image':'busybox:latest'}];self.live=copy.deepcopy(self.dep)
        with self.assertRaisesRegex(RuntimeError,'unpinned'):
            with recovery.paused([self.dep]):pass
        self.assertFalse(any('scale' in a for a in self.calls))

    def test_preexisting_unavailable_app_is_left_alone(self):
        self.dep['status']['readyReplicas']=0
        with recovery.paused([self.dep]):pass
        self.assertFalse(self.calls)

    def test_concurrent_deployment_change_prevents_pause(self):
        self.live['metadata']['uid']='new-deployment'
        with self.assertRaisesRegex(RuntimeError,'changed since'):
            with recovery.paused([self.dep]):pass
        self.assertFalse(any('scale' in a for a in self.calls))

    def test_concurrent_template_change_prevents_automatic_resume(self):
        with self.assertRaisesRegex(RuntimeError,'recovery failed'):
            with recovery.paused([self.dep]):self.live['spec']['template']['metadata']={'changed':'yes'}
        self.assertEqual(self.live['spec']['replicas'],0)
        self.assertTrue(json.loads((recovery.JOURNALS/(recovery.RUN_ID+'-paused.json')).read_text()))

    def prepare_abandoned_journal(self):
        record={'namespace':'lira','deployment':'lira','replicas':1,**recovery.deployment_fingerprint(self.dep)}
        recovery.save_pause_state(recovery.RUN_ID,[record]);self.live['spec']['replicas']=0
        owner={'pid':99999999,'start_ticks':'0','boot_id':'previous-boot'}
        recovery.write_json(recovery.JOURNALS/(recovery.RUN_ID+'-capture-owner.json'),owner)
        return owner

    def test_dead_capture_is_recovered_and_journal_cleared(self):
        self.prepare_abandoned_journal()
        result=recovery.recover_paused(recovery.RUN_ID)
        self.assertEqual(result['recovered'],['lira/lira']);self.assertEqual(self.live['spec']['replicas'],1)
        self.assertEqual(json.loads((recovery.JOURNALS/(recovery.RUN_ID+'-paused.json')).read_text()),[])

    def test_active_capture_is_not_resumed_early(self):
        owner=self.prepare_abandoned_journal()
        with patch.object(recovery,'process_identity',return_value=owner):result=recovery.recover_paused(recovery.RUN_ID)
        self.assertTrue(result['active_capture']);self.assertFalse(self.calls)

    def test_changed_replica_intent_is_not_overridden(self):
        self.prepare_abandoned_journal();self.live['spec']['replicas']=2
        with self.assertRaisesRegex(RuntimeError,'intent changed'):recovery.recover_paused(recovery.RUN_ID)
        self.assertEqual(self.live['spec']['replicas'],2)

    def test_changed_deployment_uid_is_not_recovered(self):
        self.prepare_abandoned_journal();self.live['metadata']['uid']='replacement'
        with self.assertRaisesRegex(RuntimeError,'identity/template'):recovery.recover_paused(recovery.RUN_ID)
        self.assertFalse(any('scale' in a for a in self.calls))

    def test_os_disk_journal_survives_unavailable_backup_drive(self):
        self.prepare_abandoned_journal()
        with patch.object(recovery,'reports_available',return_value=False):result=recovery.recover_paused(recovery.RUN_ID)
        self.assertEqual(result['recovered'],['lira/lira'])
        self.assertEqual(json.loads((recovery.JOURNALS/(recovery.RUN_ID+'-paused.json')).read_text()),[])
        self.assertTrue(json.loads((recovery.REPORTS/(recovery.RUN_ID+'-paused.json')).read_text()))


unittest.main(buffer=True)
