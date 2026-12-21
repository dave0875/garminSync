import datetime as dt
import tempfile
import unittest
from pathlib import Path
from cloud_wellness import acquire_wellness

DAY = dt.date(2026, 1, 1)

class WellnessTests(unittest.TestCase):
    def test_independent_metrics_and_missingness(self):
        def fail(day):
            raise RuntimeError("private detail")
        with tempfile.TemporaryDirectory() as d:
            rows = acquire_wellness({"sleep": fail, "hrv": lambda _: None, "resting_hr": lambda _: 0}, d, DAY, DAY)
            statuses = {r["metric"]: r["status"] for r in rows}
            self.assertEqual(statuses["sleep"], "error")
            self.assertEqual(statuses["hrv"], "unavailable")
            self.assertEqual(statuses["resting_hr"], "written")
            self.assertEqual(statuses["stress"], "unsupported")
            self.assertNotIn("private detail", str(rows))
    def test_idempotence_and_revisions(self):
        with tempfile.TemporaryDirectory() as d:
            for value in (1, 1, 2):
                rows = acquire_wellness({"sleep": lambda _: value}, d, DAY, DAY)
            self.assertEqual(len(list(Path(d).glob("*.json"))), 2)
            self.assertEqual(rows[0]["status"], "written")
    def test_bounded_range(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                acquire_wellness({}, d, DAY, DAY + dt.timedelta(days=31))
