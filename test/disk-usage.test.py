import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


collector = load('disk_collector', 'apps/metrics/host/collect-disk-usage.py')
api = load('disk_api', 'apps/metrics/disk-usage.py')


class DirectoryAccounting(unittest.TestCase):
    def test_backup_probe_uses_read_only_existing_lock_and_never_holds_it(self):
        with tempfile.TemporaryDirectory() as folder:
            lock = Path(folder) / 'backup.lock'
            with patch.object(collector, 'BACKUP_LOCK', lock):
                self.assertFalse(collector.backup_active())
                lock.touch()
                self.assertFalse(collector.backup_active())
                with lock.open('rb') as held:
                    collector.fcntl.flock(held, collector.fcntl.LOCK_EX | collector.fcntl.LOCK_NB)
                    self.assertTrue(collector.backup_active())
                self.assertFalse(collector.backup_active())

    def test_shared_snapshots_sparse_file_symlink_and_depth_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = root / 'snapshots' / 'one' / 'data' / 'photos'
            second = root / 'snapshots' / 'two' / 'data' / 'photos'
            first.mkdir(parents=True)
            second.mkdir(parents=True)
            payload = first / 'private-filename.jpg'
            payload.write_bytes(b'x' * 20000)
            os.link(payload, second / 'same-data.jpg')
            deep = first / 'deep' / 'deeper'
            deep.mkdir(parents=True)
            (deep / 'deep-file').write_bytes(b'y' * 10000)
            sparse = root / 'sparse'
            with sparse.open('wb') as out:
                out.truncate(4 * 2**30)
            link = root / 'shortcut'
            link.symlink_to(first, target_is_directory=True)
            result = collector.walk(root)
            rows = result['rows']
            expected = sum(p.lstat().st_blocks * 512 for p in root.rglob('*')
                           if p != second / 'same-data.jpg') + root.stat().st_blocks * 512
            self.assertEqual(result['directory_bytes'], expected)
            shared = [r for r in rows if r['kind'] == 'shared']
            self.assertEqual(len(shared), 1)
            self.assertEqual(shared[0]['path'], str(root / 'snapshots'))
            self.assertEqual(shared[0]['bytes'], payload.stat().st_blocks * 512)
            self.assertLess(result['directory_bytes'], 2**30)
            self.assertLessEqual(max(r['depth'] for r in rows), 4)
            encoded = json.dumps(rows)
            self.assertNotIn('private-filename', encoded)
            self.assertNotIn('deep-file', encoded)
            self.assertNotIn('shortcut', encoded)
            for row in rows:
                if row['kind'] == 'directory' and row['depth'] < 4:
                    self.assertEqual(row['bytes'], sum(r['bytes'] for r in rows if r['parent'] == row['id']))

    def test_nested_mount_is_excluded_even_on_same_device(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            nested = root / 'bind'
            nested.mkdir()
            (nested / 'payload').write_bytes(b'x' * 10000)
            self.assertEqual(collector.walk(root, {str(nested)})['directory_bytes'], root.stat().st_blocks * 512)

    def test_failure_offline_and_skip_preserve_last_success(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            good = dict(drive='primary', last_success=1234, rows=[{'bytes': 42}], status='ok')
            path = out / 'primary.json'
            collector.publish(path, good)
            with patch.object(collector, 'OUT', out), patch.object(collector, 'DRIVES', {'primary': ('/mnt/primary', 'uuid')}):
                for status, identity, active, failure in (
                    ('offline', RuntimeError('missing'), False, None),
                    ('skipped', (1, 2), True, None),
                    ('error', (1, 2), False, subprocess.TimeoutExpired('scan', 300)),
                    ('error', (1, 2), False, subprocess.CalledProcessError(1, 'scan', stderr=b'failed')),
                ):
                    with patch.object(collector, 'identity', side_effect=identity if isinstance(identity, Exception) else None,
                                      return_value=identity), patch.object(collector, 'backup_active', return_value=active), \
                            patch.object(collector.subprocess, 'run', side_effect=failure):
                        collector.collect()
                    saved = json.loads(path.read_text())
                    self.assertEqual(saved['status'], status)
                    self.assertEqual(saved['last_success'], 1234)
                    self.assertEqual(saved['rows'], good['rows'])

    def test_wrong_uuid_and_identity_change_refuse_publication(self):
        with patch.object(collector.subprocess, 'run', return_value=subprocess.CompletedProcess('findmnt', 0, 'wrong\n')):
            with self.assertRaises(RuntimeError):
                collector.identity('/mnt/primary', 'expected')
        with patch.object(collector, 'identity', side_effect=[(1, 2), (1, 3)]), \
                patch.object(collector, 'nested_mounts', return_value=set()), \
                patch.object(collector, 'walk', return_value={}):
            with self.assertRaisesRegex(RuntimeError, 'identity changed'):
                collector.scan('primary')


class SnapshotAPI(unittest.TestCase):
    def test_provisioned_dashboard_matches_sources(self):
        builder = load('disk_dashboard', 'apps/metrics/build-disk-dashboard.py')
        self.assertEqual(builder.dashboard(), json.loads((ROOT / 'apps/metrics/disks.json').read_text()))

    def test_staleness_and_http_allowlist(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(api, 'DATA', Path(folder)):
            collector.publish(Path(folder) / 'primary.json', dict(drive='primary', mountpoint='/mnt/primary',
                              last_success=1000, status='ok', rows=[]))
            self.assertEqual(api.snapshot('primary', now=10001)['status'], 'stale')
            self.assertEqual(api.snapshot('vault')['status'], 'awaiting')
            self.assertIsNone(api.snapshot('vault')['scanned_at'])
            server = api.ThreadingHTTPServer(('127.0.0.1', 0), api.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = 'http://127.0.0.1:' + str(server.server_port)
            try:
                with urlopen(base + '/status') as response:
                    self.assertEqual(len(json.load(response)), 3)
                with urlopen(base + '/directories?drive=primary') as response:
                    self.assertEqual(json.load(response)[0]['status'], 'stale')
                for path, code in (('/directories?drive=../../etc/passwd', 400), ('/primary.json', 404)):
                    with self.assertRaises(HTTPError) as error:
                        urlopen(base + path)
                    self.assertEqual(error.exception.code, code)
                    error.exception.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == '__main__':
    unittest.main()
