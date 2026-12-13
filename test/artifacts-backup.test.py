"""Artifacts capture lock, semantic inventory and exact-source recovery checks."""
import copy
import fcntl
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import artifacts_backup as artifacts
spec = importlib.util.spec_from_file_location('recovery', SCRIPTS / 'manual-recovery-backup.py')
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)
IMAGE = 'docker.io/library/artifacts@sha256:' + 'a' * 64


class ArtifactsBackup(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.stage = self.root / 'stage'
        self.data = self.stage / 'files/artifacts-data'
        self.data.mkdir(parents=True)
        (self.data / 'blobs').mkdir()
        (self.data / '.initialized').write_bytes(b'artifacts-data-v1\n')
        (self.data / '.artifacts.lock').touch(mode=0o600)
        self.scratch = self.root / 'scratch'
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.executescript('''
                PRAGMA user_version=1;
                CREATE TABLE artifacts(id INTEGER PRIMARY KEY,head INTEGER,current INTEGER,format TEXT);
                CREATE TABLE versions(artifact_id REFERENCES artifacts(id),number INTEGER,digest TEXT,source TEXT,title TEXT,slug TEXT,sdk_version INTEGER);
                CREATE TABLE requests(operation TEXT,receipt TEXT);
                INSERT INTO artifacts VALUES(1,1,1,'markdown');
                INSERT INTO versions VALUES(1,1,'immutable-digest','# Fixture','Fixture','fixture',1);
                INSERT INTO requests VALUES('create_artifact','{"artifact_id":1,"version":1}');
            ''')
            db.execute('UPDATE versions SET digest=?', (artifacts.version_digest('Fixture', 'fixture', 'markdown', '# Fixture', 1),))
        self.deployment = {'metadata': {'namespace': 'artifacts', 'name': 'artifacts', 'uid': 'fixture'},
                            'spec': {'replicas': 1, 'selector': {'matchLabels': {'app': 'artifacts'}},
                                     'template': {'spec': {'containers': [{'name': 'artifacts', 'image': IMAGE}],
                                        'volumes': [{'hostPath': {'path': '/mnt/primary/k3s-storage/artifacts-data', 'type': 'Directory'}}]}}},
                            'status': {'readyReplicas': 0}}
        (self.stage / 'cluster').mkdir()
        (self.stage / 'cluster/deployments.json').write_text(json.dumps({'items': [self.deployment]}))
        self.capture = {'sqlite': {'files/artifacts-data/artifacts.sqlite': {}},
                        'artifacts': artifacts.inspect_data(self.data, self.scratch)}
        (self.stage / 'capture.json').write_text(json.dumps(self.capture))
        extras = self.stage / 'extras'
        extras.mkdir()
        archive = extras / 'artifacts-source.tar'
        with tarfile.open(archive, 'w', format=tarfile.PAX_FORMAT, pax_headers={'comment': 'b' * 40}) as tar:
            for name in ['go.mod', 'go.sum', 'cmd/artifacts/main.go', 'web/viewer.ts', 'migrations/001_library.sql']:
                item = tarfile.TarInfo(name)
                item.size = 7
                tar.addfile(item, io.BytesIO(b'fixture'))
        info = {'image_reference': IMAGE, 'git_revision': 'b' * 40, 'sha256': artifacts.digest_file(archive)}
        (extras / 'artifacts-source.json').write_text(json.dumps(info))

    def test_snapshot_and_historical_coverage(self):
        self.assertEqual(artifacts.verify_snapshot(self.stage, self.scratch), {'artifacts': 1, 'versions': 1, 'media': 0})
        historical = self.root / 'historical'
        (historical / 'cluster').mkdir(parents=True)
        (historical / 'cluster/deployments.json').write_text('{"items":[]}')
        self.assertIsNone(artifacts.verify_snapshot(historical, self.scratch))
        (historical / 'extras').mkdir()
        (historical / 'extras/artifacts-required.json').write_text('{}')
        with self.assertRaisesRegex(RuntimeError, 'coverage'):
            artifacts.verify_snapshot(historical, self.scratch)

    def test_missing_source_or_inventory_never_passes(self):
        (self.stage / 'extras/artifacts-source.tar').write_bytes(b'corrupt')
        with self.assertRaisesRegex(RuntimeError, 'archive differs'):
            artifacts.verify_snapshot(self.stage, self.scratch)
        self.capture['artifacts']['versions'] = []
        (self.stage / 'capture.json').write_text(json.dumps(self.capture))
        with self.assertRaisesRegex(RuntimeError, 'inventory differs'):
            artifacts.verify_snapshot(self.stage, self.scratch)

    def test_broken_relations_and_receipts_fail(self):
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute('DELETE FROM requests')
        with self.assertRaisesRegex(RuntimeError, 'receipt inventory'):
            artifacts.inspect_data(self.data, self.scratch)
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute('INSERT INTO versions VALUES(999,1,?,?,?,?,?)', ('digest', 'lost owner', 'Title', 'title', 1))
        with self.assertRaisesRegex(RuntimeError, 'foreign keys'):
            artifacts.inspect_data(self.data, self.scratch)

    def test_committed_wal_is_read_without_mutating_snapshot(self):
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute("UPDATE versions SET source='committed in WAL'")
            db.execute('UPDATE versions SET digest=?', (artifacts.version_digest('Fixture', 'fixture', 'markdown', 'committed in WAL', 1),))
            db.commit()
            before = {p.name: artifacts.digest_file(p) for p in self.data.glob('artifacts.sqlite*')}
            result = artifacts.inspect_data(self.data, self.scratch)
            self.assertEqual(result['versions'][0][3], hashlib.sha256(b'committed in WAL').hexdigest())
            self.assertEqual(before, {p.name: artifacts.digest_file(p) for p in self.data.glob('artifacts.sqlite*')})

    def test_server_lock_prevents_capture_even_if_unready(self):
        with (self.data / '.artifacts.lock').open('r+b') as writer:
            fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError, 'writer lock'):
                with recovery.artifacts_directory_lock(self.data, timeout=0):
                    self.fail('entered a copy while a writer owned the directory')
        with recovery.artifacts_directory_lock(self.data):
            with (self.data / '.artifacts.lock').open('r+b') as other:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_unready_artifacts_writer_is_paused_and_original_intent_restored(self):
        live = copy.deepcopy(self.deployment)
        calls = []
        def command(args, **kwargs):
            calls.append(args)
            if 'get' in args:
                return json.dumps({'items': []} if 'pods' in args else live)
            if 'scale' in args:
                live['spec']['replicas'] = int(next(a.split('=')[1] for a in args if a.startswith('--replicas=')))
            return ''
        with patch.object(recovery, 'command', side_effect=command), \
             patch.object(recovery, 'save_pause_state'), patch.object(recovery, 'log'):
            with recovery.paused([self.deployment]):
                self.assertEqual(live['spec']['replicas'], 0)
            self.assertEqual(live['spec']['replicas'], 1)
        self.assertEqual(sum('scale' in c for c in calls), 2)

    def test_preexisting_source_corruption_cannot_get_a_passing_receipt(self):
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE versions SET source='changed without a new digest'")
        with self.assertRaisesRegex(RuntimeError, 'version digest differs'):
            artifacts.inspect_data(self.data, self.scratch)

    def test_owner_source_restore_receipts_are_included(self):
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE requests SET operation='restore_source'")
        self.assertEqual(len(artifacts.inspect_data(self.data, self.scratch)['versions']), 1)

    def media_fixture(self):
        bound = 'm_' + 'a' * 22
        unattached = 'm_' + 'b' * 22
        rows = []
        for media_id, content in [(bound, b'original bound bytes'), (unattached, b'unattached library bytes')]:
            digest = hashlib.sha256(content).hexdigest()
            blob = self.data / 'blobs' / digest[:2] / digest
            blob.parent.mkdir(exist_ok=True)
            blob.write_bytes(content)
            rows.append((media_id, digest, len(content), 'image/png', 4, 3, 0, 'owner'))
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.executescript('''
                PRAGMA user_version=2;
                ALTER TABLE artifacts ADD COLUMN owner_id TEXT DEFAULT 'owner';
                CREATE TABLE media(id TEXT PRIMARY KEY,digest TEXT,size INTEGER,type TEXT,width INTEGER,height INTEGER,duration_ms INTEGER,owner_id TEXT);
                CREATE TABLE version_media(artifact_id REFERENCES artifacts(id),number INTEGER,alias TEXT,media_id REFERENCES media(id));
            ''')
            db.executemany('INSERT INTO media VALUES(?,?,?,?,?,?,?,?)', rows)
            db.execute('INSERT INTO version_media VALUES(1,1,?,?)', ('bench', bound))
            db.execute('UPDATE versions SET digest=?', (artifacts.version_digest('Fixture', 'fixture', 'markdown', '# Fixture', 1, {'bench': bound}),))
            for media_id, digest, size, *_ in rows:
                db.execute('INSERT INTO requests VALUES(?,?)', ('store_media', json.dumps({'id': media_id, 'sha256': digest, 'size': size})))
        return rows

    def test_media_inventory_includes_bound_and_unattached_files(self):
        rows = self.media_fixture()
        report = artifacts.inspect_data(self.data, self.scratch)
        self.assertEqual(len(report['media']), 2)
        self.assertEqual(report['bindings'], [[1, 1, 'bench', rows[0][0]]])
        self.capture['artifacts'] = report
        (self.stage / 'capture.json').write_text(json.dumps(self.capture))
        self.assertEqual(artifacts.verify_snapshot(self.stage, self.scratch)['media'], 2)

    def test_missing_unattached_blob_fails_even_with_healthy_sqlite(self):
        rows = self.media_fixture()
        digest = rows[1][1]
        (self.data / 'blobs' / digest[:2] / digest).unlink()
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
        with self.assertRaisesRegex(RuntimeError, 'blob is missing'):
            artifacts.inspect_data(self.data, self.scratch)

    def test_same_size_blob_corruption_fails(self):
        rows = self.media_fixture()
        digest = rows[0][1]
        blob = self.data / 'blobs' / digest[:2] / digest
        blob.write_bytes(b'x' * blob.stat().st_size)
        with self.assertRaisesRegex(RuntimeError, 'blob hash differs'):
            artifacts.inspect_data(self.data, self.scratch)

    def test_binding_ownership_and_full_manifest_digest_are_checked(self):
        rows = self.media_fixture()
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute('UPDATE media SET owner_id=? WHERE id=?', ('other', rows[0][0]))
        with self.assertRaisesRegex(RuntimeError, 'media owner differs'):
            artifacts.inspect_data(self.data, self.scratch)
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE media SET owner_id='owner'")
            db.execute('DELETE FROM version_media')
        with self.assertRaisesRegex(RuntimeError, 'version digest differs'):
            artifacts.inspect_data(self.data, self.scratch)


if __name__ == '__main__':
    unittest.main()
