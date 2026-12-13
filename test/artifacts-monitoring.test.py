import datetime as dt
import importlib.util
from pathlib import Path
import unittest

path = Path(__file__).resolve().parents[1] / 'monitoring/artifacts/probe.py'
spec = importlib.util.spec_from_file_location('artifacts_probe', path)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class ProbeTests(unittest.TestCase):
    def status(self):
        return dict(schema=3, started_at='2026-12-13T20:00:00Z', read_only=False, draining=False,
                    database_bytes=4096, wal_bytes=0, blob_bytes=100, orphan_bytes=0,
                    reserved_bytes=0, used_bytes=4196, budget_bytes=10 * 2**30,
                    free_bytes=200 * 2**30, minimum_free_bytes=100 * 2**30,
                    severity='ok', save_errors_total=0, save_busy_total=0)

    def test_capacity_and_save_failure_are_observable_without_values(self):
        status = self.status()
        self.assertEqual(probe.service_faults(status, {}), [])
        status.update(severity='warning', save_errors_total=1, save_busy_total=1)
        self.assertEqual(len(probe.service_faults(status, {})), 3)
        self.assertEqual(probe.service_faults(status, status), ['durable storage capacity warning'])
        reset = {**status, 'started_at': 'another-process'}
        self.assertEqual(len(probe.service_faults(status, reset)), 3)
        status['used_bytes'] = 'private text'
        with self.assertRaisesRegex(probe.Fault, 'contract'):
            probe.service_faults(status, {})

    def test_large_wal_orphans_and_read_only_do_not_report_healthy(self):
        status = self.status()
        status.update(wal_bytes=128 * 2**20, orphan_bytes=2 * 2**30, read_only=True)
        self.assertEqual(len(probe.service_faults(status, {})), 3)

    def test_interruption_and_backup_coverage_thresholds(self):
        now = dt.datetime(2026, 12, 13, 20, tzinfo=dt.timezone.utc).timestamp()
        receipt = {'passed': True, 'time_utc': '2026-12-13T19:00:00Z',
                   'artifacts': {'synthetic_fixture': True, 'state_keys': 1, 'checkpoints': 3}}
        record = {'namespace': 'artifacts', 'paused_utc': '2026-12-13T19:58:31Z'}
        self.assertEqual(probe.node_faults([[record]], receipt, {'artifacts_pause_seconds': 5}, now), [])
        record['paused_utc'] = '2026-12-13T19:58:30Z'
        self.assertEqual(len(probe.node_faults([[record]], receipt, {}, now)), 1)
        receipt['time_utc'] = '2026-12-11T19:00:00Z'
        receipt['artifacts'] = {}
        self.assertEqual(len(probe.node_faults([], receipt, {'artifacts_pause_seconds': 90}, now)), 3)


if __name__ == '__main__':
    unittest.main()
