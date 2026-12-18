"""Unit tests for the fleet-log check-in report. Run: python3 -m unittest discover tests"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

from dayssince import config
from dayssince.fleetlog import build_report

TZ = timezone(timedelta(hours=-5))
NEXT = datetime(2026, 11, 30, 9, 0, tzinfo=TZ)


def report(**kw):
    args = dict(plugged=False, battery=76.4, volts=3.912, wake_reason="alarm", days_shown=41,
                panel_draw="unchanged", next_report_by=NEXT, problems=[])
    args.update(kw)
    return build_report(**args)


class BuildReportTests(unittest.TestCase):
    def test_battery_wake_promises_the_next_alarm(self):
        level, message, md = report()
        self.assertEqual(level, "INFO")
        self.assertEqual(md["next_report_by"], "2026-11-30T09:00:00-05:00")  # HQ needs the offset
        self.assertEqual(md["power_mode"], "battery")
        self.assertEqual(md["battery_state"], "discharging")
        self.assertEqual(md["battery_pct"], "76")
        self.assertEqual(md["battery_v"], "3.912")
        self.assertEqual(md["battery_alert_v"], str(config.BATTERY_ALERT_V))
        self.assertIn("next report by Mon 09:00", message)

    def test_plugged_is_charging(self):
        _, _, md = report(plugged=True)
        self.assertEqual((md["power_mode"], md["battery_state"]), ("plugged", "charging"))

    def test_levels(self):
        self.assertEqual(report(panel_draw="fetch-failed")[0], "WARN")
        self.assertEqual(report(panel_draw="failed")[0], "ERROR")
        level, message, _ = report(problems=["RTC alarm not armed: boom"])
        self.assertEqual(level, "ERROR")
        self.assertIn("RTC alarm not armed", message)

    def test_metadata_is_strings_and_under_the_cap(self):
        _, _, md = report()
        self.assertTrue(all(isinstance(v, str) for v in md.values()))
        self.assertLessEqual(len(md) + 1, 20)  # +host; HQ keeps 20 keys

    def test_unknown_battery(self):
        _, message, md = report(battery=None, volts=None)
        self.assertNotIn("battery_pct", md)
        self.assertIn("battery unknown", message)


if __name__ == "__main__":
    unittest.main()
