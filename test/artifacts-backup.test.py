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

    def state_fixture(self):
        self.media_fixture()
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.executescript('''
                PRAGMA user_version=3;
                ALTER TABLE artifacts ADD COLUMN persistence TEXT DEFAULT 'none';
                ALTER TABLE artifacts ADD COLUMN state_schema TEXT DEFAULT '';
                ALTER TABLE artifacts ADD COLUMN generation INTEGER DEFAULT 0;
                ALTER TABLE artifacts ADD COLUMN archived_at TEXT;
                CREATE TABLE kv(owner_id TEXT,artifact_id REFERENCES artifacts(id),key TEXT,value TEXT,revision INTEGER,tombstone INTEGER);
                CREATE TABLE checkpoints(id INTEGER PRIMARY KEY,owner_id TEXT,artifact_id REFERENCES artifacts(id),version INTEGER,generation INTEGER,state_schema TEXT,reason TEXT,snapshot TEXT,created_at TEXT);
                INSERT INTO artifacts(id,head,current,format,owner_id,persistence,state_schema,generation) VALUES(2,2,2,'html','owner','kv','counter.v1',2);
                INSERT INTO kv VALUES('owner',2,'counter','42',2,0);
                INSERT INTO kv VALUES('owner',2,'gone','null',3,1);
                INSERT INTO checkpoints VALUES(1,'owner',2,0,0,'counter.v1','activation','[]','2026-12-13T12:00:00Z');
            ''')
            for version, source in [(1, '<button>Counter</button>'), (2, '<button>New counter</button>')]:
                digest = artifacts.version_digest('Counter', 'counter', 'html', source, 1, {}, 'kv', 'counter.v1')
                db.execute('INSERT INTO versions VALUES(2,?,?,?,?,?,1)', (version, digest, source, 'Counter', 'counter'))
                db.execute('INSERT INTO requests VALUES(?,?)', ('create_artifact' if version == 1 else 'add_version', json.dumps({'artifact_id': 2, 'version': version})))
            snapshot = json.dumps([{'key': 'counter', 'value': 41, 'revision': 1, 'tombstone': False}], separators=(',', ':'))
            db.execute('INSERT INTO checkpoints VALUES(2,?,?,?,?,?,?,?,?)', ('owner', 2, 1, 1, 'counter.v1', 'activation', snapshot, '2026-12-13T12:01:00Z'))

    def test_saved_data_and_checkpoints_have_private_hash_inventories(self):
        self.state_fixture()
        observed = artifacts.inspect_data(self.data, self.scratch)
        self.assertEqual(len(observed['state']), 2)
        self.assertEqual(len(observed['checkpoints']), 2)
        self.assertNotIn('counter', json.dumps(observed['state']))
        self.assertNotIn('"value": 41', json.dumps(observed))
        self.assertEqual(observed['state'][0][2], hashlib.sha256(b'42').hexdigest())

    def test_stateful_setup_without_an_active_version_is_valid(self):
        self.state_fixture()
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute('UPDATE artifacts SET current=0 WHERE id=2')
        self.assertEqual(len(artifacts.inspect_data(self.data, self.scratch)['contracts']), 2)

    def test_wrong_state_owner_and_checkpoint_contract_fail(self):
        self.state_fixture()
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE kv SET owner_id='other'")
        with self.assertRaisesRegex(RuntimeError, 'owner differs'):
            artifacts.inspect_data(self.data, self.scratch)
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE kv SET owner_id='owner'")
            db.execute("UPDATE checkpoints SET state_schema='wrong.v1'")
        with self.assertRaisesRegex(RuntimeError, 'checkpoint contract'):
            artifacts.inspect_data(self.data, self.scratch)

    def test_invalid_state_json_depth_and_tombstones_fail(self):
        self.state_fixture()
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE kv SET value=? WHERE key='counter'", ('[' * 33 + '0' + ']' * 33,))
        with self.assertRaisesRegex(RuntimeError, 'depth'):
            artifacts.inspect_data(self.data, self.scratch)
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE kv SET value='42' WHERE key='counter'")
            db.execute("UPDATE kv SET value='42' WHERE tombstone=1")
        with self.assertRaisesRegex(RuntimeError, 'tombstone'):
            artifacts.inspect_data(self.data, self.scratch)

    def test_state_inventory_changes_when_an_acknowledged_value_changes(self):
        self.state_fixture()
        before = artifacts.inspect_data(self.data, self.scratch)
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE kv SET value='43',revision=3 WHERE key='counter'")
        self.assertNotEqual(before['state'], artifacts.inspect_data(self.data, self.scratch)['state'])

    def test_near_limit_html_json_and_large_numbers_remain_valid(self):
        self.state_fixture()
        value = '"' + '<' * 60000 + '"'
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE kv SET value=? WHERE key='counter'", (value,))
            snapshot = '[{"key":"counter","value":' + value + ',"revision":1,"tombstone":false}]'
            db.execute('UPDATE checkpoints SET snapshot=? WHERE id=2', (snapshot,))
        self.assertEqual(len(artifacts.inspect_data(self.data, self.scratch)['checkpoints']), 2)
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE kv SET value=? WHERE key='counter'", ('1' * 10000,))
        self.assertEqual(len(artifacts.inspect_data(self.data, self.scratch)['state']), 2)

    def test_new_copy_receipts_count_as_publications(self):
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE requests SET operation='copy_artifact'")
        self.assertEqual(len(artifacts.inspect_data(self.data, self.scratch)['versions']), 1)

    def test_rebuildable_search_does_not_change_recovery_inventory(self):
        self.state_fixture()
        before = artifacts.inspect_data(self.data, self.scratch)
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.executescript("""
                CREATE VIRTUAL TABLE page_search USING fts5(body, path UNINDEXED, version UNINDEXED);
                INSERT INTO page_search(rowid,body,path,version) VALUES(257,'# Fixture','',1);
                PRAGMA user_version=4;
            """)
        self.assertEqual(before, artifacts.inspect_data(self.data, self.scratch))
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute('PRAGMA user_version=7')
        with self.assertRaisesRegex(RuntimeError, 'Unsupported Artifacts recovery schema'):
            artifacts.inspect_data(self.data, self.scratch)

    def dataset_fixture(self):
        self.state_fixture()
        sha = lambda value: hashlib.sha256(value.encode()).hexdigest()
        body = '{"type":"object","properties":{"x":{"type":"string"}},"additionalProperties":false}'
        data = '{"x":"private 結果"}'
        previous = ''
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.executescript("""
                PRAGMA user_version=5;
                CREATE TABLE dataset_schemas(artifact_id,body);
                CREATE TABLE dataset_records(seq,artifact_id,record_id,data,revision,ingested_at,writer,digest,supersedes,reason);
                INSERT INTO artifacts(id,head,current,format,owner_id) VALUES(3,3,3,'dataset','owner');
            """)
            db.execute('INSERT INTO dataset_schemas VALUES(3,?)', (body,))
            for n, op in enumerate(['create_artifact','append_records','correct_records'], 1):
                batch = []
                if n > 1:
                    rid = 'r_' + str(n)*32
                    row = dict(record_id=rid, data=json.loads(data), revision=n, ingested_at='stamp', writer='fixture', digest=sha(data))
                    if n == 3:
                        row.update(supersedes='r_' + '2'*32, reason='private reason')
                    batch.append(row)
                    db.execute('INSERT INTO dataset_records VALUES(?,3,?,?,?,"stamp","fixture",?,?,?)',
                               (n,rid,data,n,sha(data),row.get('supersedes'),row.get('reason','')))
                source = json.dumps(dict(schema_digest=sha(body), parent_digest=previous, batch_digest=sha(artifacts.go_json(batch)),
                                         history_count=n-1, record_count=min(n-1,1)))
                previous = artifacts.version_digest('Table','table','dataset',source,1)
                db.execute('INSERT INTO versions VALUES(3,?,?,?,"Table","table",1)', (n,previous,source))
                db.execute('INSERT INTO requests VALUES(?,?)', (op,json.dumps(dict(artifact_id=3,version=n))))

    def test_html_binding_pins_are_digest_covered(self):
        self.dataset_fixture()
        bindings = {'live': {'artifact_id': 3, 'revision': 'current'}, 'base': {'artifact_id': 3, 'revision': 1}}
        digest = artifacts.version_digest('Dashboard', 'dashboard', 'html', '<p>', 1, datasets=bindings)
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.executescript("""
                PRAGMA user_version=6;
                CREATE TABLE html_datasets(artifact_id,version,alias,dataset_id,revision);
                INSERT INTO artifacts(id,head,current,format,owner_id) VALUES(4,1,0,'html','owner');
                INSERT INTO html_datasets VALUES (4,1,'base',3,1),(4,1,'live',3,0);
                CREATE TABLE events(owner_id,artifact_id,version,operation);
            """)
            db.execute('INSERT INTO versions VALUES(4,1,?,"<p>","Dashboard","dashboard",1)', (digest,))
            db.execute('INSERT INTO requests VALUES(?,?)', ('create_artifact', json.dumps(dict(artifact_id=4,version=1))))
        artifacts.inspect_data(self.data, self.scratch)
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute('UPDATE artifacts SET current=1 WHERE id=4')
        with self.assertRaisesRegex(RuntimeError, 'activation is missing'):
            artifacts.inspect_data(self.data, self.scratch)
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("INSERT INTO events VALUES ('owner',4,1,'activate')")
        artifacts.inspect_data(self.data, self.scratch)
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE html_datasets SET revision=2 WHERE alias='base'")
        with self.assertRaisesRegex(RuntimeError, 'version digest differs'):
            artifacts.inspect_data(self.data, self.scratch)

    def test_dataset_history_is_checked_without_record_disclosure(self):
        self.dataset_fixture()
        inventory = artifacts.inspect_data(self.data,self.scratch)
        self.assertEqual(inventory['datasets'][0][-2:], [2,1])
        self.assertNotIn('private', json.dumps(inventory))
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE dataset_records SET reason='changed' WHERE revision=3")
        with self.assertRaisesRegex(RuntimeError, 'Dataset batch'):
            artifacts.inspect_data(self.data,self.scratch)

    def register_fixture(self):
        self.state_fixture()
        inventory = artifacts.inspect_data(self.data, self.scratch)
        fixture = {'synthetic': True, 'artifact_id': 2, 'current_version': 2, 'key': 'counter',
                   'versions': [{'version': row[1], 'digest': row[2]} for row in inventory['versions'] if row[0] == 2],
                   'media': [{'id': row[0], 'sha256': row[1], 'size': row[2]} for row in inventory['media']]}
        (self.stage / 'extras/artifacts-fixture.json').write_text(json.dumps(fixture))
        return inventory

    def test_synthetic_fixture_uses_acknowledged_capture_value(self):
        inventory = self.register_fixture()
        descriptor = artifacts.fixture_descriptor(self.stage, inventory)
        self.assertEqual(descriptor['expected_value_sha256'], hashlib.sha256(b'42').hexdigest())
        with sqlite3.connect(self.data / 'artifacts.sqlite') as db:
            db.execute("UPDATE kv SET value='43',revision=3 WHERE key='counter'")
        descriptor = artifacts.fixture_descriptor(self.stage, artifacts.inspect_data(self.data, self.scratch))
        self.assertEqual(descriptor['expected_value_sha256'], hashlib.sha256(b'43').hexdigest())

    def test_registered_fixture_cannot_silently_lose_state_or_descriptor(self):
        inventory = self.register_fixture()
        for field in ['state', 'checkpoints', 'media']:
            missing = {**inventory, field: []}
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                artifacts.fixture_descriptor(self.stage, missing)
        (self.stage / 'extras/artifacts-required.json').write_text('{"synthetic_fixture_required":true}')
        (self.stage / 'extras/artifacts-fixture.json').unlink()
        with self.assertRaisesRegex(RuntimeError, 'descriptor is missing'):
            artifacts.fixture_descriptor(self.stage, inventory)


if __name__ == '__main__':
    unittest.main()
