"""Regression tests for the configurable daily resume schedule."""
from datetime import datetime, timedelta, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest
from zoneinfo import ZoneInfo

spec = spec_from_file_location("poll_schedule", Path(__file__).resolve().parents[1] / "custom_components/suez_enhanced/poll_schedule.py")
module = module_from_spec(spec)
spec.loader.exec_module(module)
PARIS = ZoneInfo("Europe/Paris")


class PollScheduleTests(unittest.TestCase):
    def test_confirmed(self):
        now = datetime(2026, 12, 11, 13, 53, tzinfo=PARIS)
        self.assertEqual(module.next_check(now, True), datetime(2026, 12, 12, 5, tzinfo=timezone.utc))

    def test_custom_time(self):
        now = datetime(2026, 12, 11, 13, 53, tzinfo=PARIS)
        self.assertEqual(module.next_check(now, True, "10:30"), datetime(2026, 12, 12, 9, 30, tzinfo=timezone.utc))

    def test_missing(self):
        now = datetime(2026, 12, 11, 13, 53, tzinfo=PARIS)
        self.assertEqual(module.next_check(now, False), now.astimezone(timezone.utc) + timedelta(hours=1))

    def test_spring_dst(self):
        now = datetime(2026, 3, 28, 13, tzinfo=PARIS)
        self.assertEqual(module.next_check(now, True), datetime(2026, 3, 29, 4, tzinfo=timezone.utc))

    def test_autumn_dst(self):
        now = datetime(2026, 10, 24, 13, tzinfo=PARIS)
        self.assertEqual(module.next_check(now, True), datetime(2026, 10, 25, 5, tzinfo=timezone.utc))

    def test_invalid_option(self):
        now = datetime(2026, 12, 11, 13, 53, tzinfo=PARIS)
        self.assertEqual(module.next_check(now, True, "invalid"), module.next_check(now, True))


if __name__ == "__main__":
    unittest.main()
