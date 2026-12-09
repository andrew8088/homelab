#!/usr/bin/env python3
import datetime as dt
import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from backup_policy import select


class Policy(unittest.TestCase):
    def test_minimum_two_and_legacy_protection(self):
        self.assertEqual(select(['20261201T120000Z']), [])
        self.assertEqual(select(['20261201T120000Z', '20261202T120000Z']), [])
        self.assertEqual(select(['20261201T120000Z', '20261202T120000Z', '20261203T120000Z'],
                                protected=['20261201T120000Z']), [])

    def test_daily_is_distinct_calendar_days_in_toronto(self):
        runs = ['20261201T010000Z', '20261201T040000Z', '20261201T060000Z', '20261202T120000Z']
        # 01:00 and 04:00 UTC are the same previous local day.
        self.assertEqual(select(runs, daily=3), ['20261201T010000Z'])

    def test_large_gap_keeps_populated_weeks_and_months(self):
        runs = ['20240101T120000Z', '20250101T120000Z', '20260101T120000Z']
        self.assertEqual(select(runs, monthly=3), [])

    def test_daily_weekly_monthly_are_unioned(self):
        now = dt.datetime(2026, 12, 8, 12)
        runs = [(now - dt.timedelta(days=i)).strftime('%Y%m%dT%H%M%SZ') for i in range(400)]
        removed = set(select(runs, daily=14, weekly=8, monthly=12))
        self.assertFalse(removed & set(runs[:14]))
        retained = set(runs) - removed
        self.assertGreaterEqual(len({r[:6] for r in retained}), 12)
        self.assertLess(len(retained), 40)

    def test_invalid_run_refused(self):
        with self.assertRaises(ValueError):
            select(['../../unsafe'])


if __name__ == '__main__':
    unittest.main()
