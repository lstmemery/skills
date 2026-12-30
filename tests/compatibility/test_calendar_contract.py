"""ICS parsing keeps producing the exact event JSON in the shared corpus."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility.builders import golden, load_module


CALENDAR = load_module("compat_calendar", "skills-local/nextcloud-calendar/nextcloud_calendar.py")


class CalendarCompatibilityTests(unittest.TestCase):
    def test_ics_events_match_goldens(self):
        for case in golden("calendar")["cases"]:
            with self.subTest(case=case["name"]):
                events = [CALENDAR.event_from_ics(ics) for ics in case["ics"]]
                self.assertEqual(events, case["events"])


if __name__ == "__main__":
    unittest.main()
