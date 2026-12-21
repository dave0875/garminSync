import datetime as dt
import fcntl
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloud_wellness import (
    METRICS, WellnessAcquisitionStopped, acquire_wellness, wellness_fetchers,
)

DAY = dt.date(2026, 1, 1)


class FakeClient:
    def __init__(self):
        self.calls = []

    def endpoint(self, name, *args):
        self.calls.append((name, *args))
        return {"example": args, "metric": name}

    def get_sleep_data(self, day):
        return self.endpoint("sleep", day)

    def get_hrv_data(self, day):
        return self.endpoint("hrv", day)

    def get_rhr_day(self, day):
        return self.endpoint("resting_hr", day)

    def get_stress_data(self, day):
        return self.endpoint("stress", day)

    def get_body_battery(self, startdate, enddate):
        return self.endpoint("body_battery", startdate, enddate)

    def get_training_status(self, day):
        return self.endpoint("training", day)

    def get_training_readiness(self, day):
        return self.endpoint("training_readiness", day)

    def get_daily_training_status(self, day):
        return self.endpoint("training_load", day)

    def get_max_metrics(self, day):
        return self.endpoint("vo2max", day)


class WellnessTests(unittest.TestCase):
    def test_independent_metrics_and_missingness(self):
        def fail(day):
            raise RuntimeError("private detail")
        with tempfile.TemporaryDirectory() as d:
            rows = acquire_wellness({"sleep": fail, "hrv": lambda _: None,
                                     "resting_hr": lambda _: 0, "stress": lambda _: [],
                                     "body_battery": lambda _: {}, "training": lambda _: False},
                                    d, DAY, DAY)
            statuses = {r["metric"]: r["status"] for r in rows}
            self.assertEqual(statuses["sleep"], "error")
            self.assertEqual(statuses["hrv"], "unavailable")
            self.assertEqual(statuses["resting_hr"], "written")
            self.assertEqual(statuses["stress"], "unavailable")
            self.assertEqual(statuses["body_battery"], "unavailable")
            self.assertEqual(statuses["training"], "written")
            self.assertEqual(statuses["vo2max"], "unsupported")
            self.assertNotIn("private detail", str(rows))

    def test_idempotence_and_revisions(self):
        with tempfile.TemporaryDirectory() as d:
            for value, status in ((1, "written"), (1, "unchanged"), (2, "written")):
                rows = acquire_wellness({"sleep": lambda _: value}, d, DAY, DAY)
                self.assertEqual(rows[0]["status"], status)
            self.assertEqual(len(list(Path(d).glob("*.json"))), 2)

    def test_bounded_range(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                acquire_wellness({}, d, DAY, DAY + dt.timedelta(days=31))
            with self.assertRaises(ValueError):
                acquire_wellness({}, d, DAY, DAY - dt.timedelta(days=1))
            with self.assertRaises(ValueError):
                acquire_wellness({}, d, dt.datetime.now(), DAY)

    def test_actual_method_mapping_two_days(self):
        client = FakeClient()
        fetchers = wellness_fetchers(client)
        self.assertEqual(tuple(fetchers), METRICS)
        self.assertEqual(client.calls, [])
        with tempfile.TemporaryDirectory() as d:
            rows = acquire_wellness(fetchers, d, DAY, DAY + dt.timedelta(days=1))
            self.assertEqual(len(rows), 2 * len(METRICS))
            self.assertTrue(all(row["status"] == "written" for row in rows))
            for day in ("2026-01-01", "2026-01-02"):
                for metric in METRICS:
                    expected = (metric, day, day) if metric == "body_battery" else (metric, day)
                    self.assertIn(expected, client.calls)
                    artifact, = Path(d).glob(f"{day}-{metric}-*.json")
                    value = json.loads(artifact.read_bytes())
                    self.assertEqual(value["date"], day)
                    self.assertEqual(value["metric"], metric)
                    self.assertEqual(value["source"], "cloud")
                    self.assertEqual(value["payload"]["metric"], metric)
                    self.assertEqual(artifact.stat().st_mode & 0o777, 0o600)

    def test_fatal_rate_limit_stops_further_requests(self):
        class Throttled(Exception):
            pass
        calls = []
        def throttle(day):
            calls.append(day)
            raise Throttled("sensitive debug context")
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(WellnessAcquisitionStopped, "^wellness acquisition stopped$"):
                acquire_wellness({"sleep": throttle, "hrv": lambda _: self.fail("continued requests")},
                                 d, DAY, DAY, fatal_errors=(Throttled,))
            self.assertEqual(calls, [DAY.isoformat()])

    def test_not_found_does_not_stop_other_endpoints(self):
        class NotFound(Exception):
            pass
        def missing(day):
            raise NotFound("private")
        with tempfile.TemporaryDirectory() as d:
            rows = acquire_wellness({"sleep": missing, "hrv": lambda _: {"synthetic": 1}},
                                  d, DAY, DAY, unavailable_errors=(NotFound,))
            self.assertEqual(rows[0]["status"], "unavailable")
            self.assertEqual(rows[1]["status"], "written")

    def test_private_staging_and_no_symlink_follow(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            public = root / "public"
            public.mkdir(mode=0o755)
            # The GORF job deliberately uses umask 077.
            public.chmod(0o755)
            with self.assertRaises(ValueError):
                acquire_wellness({}, public, DAY, DAY)
            private = root / "private"
            private.mkdir(mode=0o700)
            link = root / "link"
            link.symlink_to(private, target_is_directory=True)
            with self.assertRaises(ValueError):
                acquire_wellness({}, link, DAY, DAY)
            rows = acquire_wellness({"sleep": lambda _: 1}, private, DAY, DAY)
            self.assertEqual(rows[0]["status"], "written")
            artifact, = private.glob("*.json")
            target = root / "outside"
            target.write_bytes(artifact.read_bytes())
            original = target.read_bytes()
            artifact.unlink()
            artifact.symlink_to(target)
            rows = acquire_wellness({"sleep": lambda _: 1}, private, DAY, DAY)
            self.assertEqual(rows[0]["status"], "error")
            self.assertEqual(target.read_bytes(), original)
            self.assertTrue(artifact.is_symlink())
            self.assertFalse(list(private.glob(".pending-*")))

    def test_recovers_abandoned_pending_name_after_link(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fetchers = {"sleep": lambda _: {"synthetic": 1}}
            self.assertEqual(acquire_wellness(fetchers, root, DAY, DAY)[0]["status"], "written")
            artifact, = root.glob("*.json")
            original = artifact.read_bytes()
            # Process killed after canonical link but before temp-name unlink.
            pending = root / (".pending-" + "a" * 32)
            os.link(artifact, pending)
            self.assertEqual(artifact.stat().st_nlink, 2)
            # Older candidate also used private eight-character temp names.
            legacy = root / ".pending-abcd_123"
            legacy.write_bytes(b"incomplete synthetic data")
            legacy.chmod(0o600)
            rows = acquire_wellness(fetchers, root, DAY, DAY)
            self.assertEqual(rows[0]["status"], "unchanged")
            self.assertEqual(artifact.read_bytes(), original)
            self.assertEqual(artifact.stat().st_nlink, 1)
            self.assertFalse(pending.exists())
            self.assertFalse(legacy.exists())

    def test_unrecognized_pending_hardlink_fails_without_mutation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            unrelated = root / "unrelated"
            unrelated.write_bytes(b"synthetic")
            unrelated.chmod(0o600)
            pending = root / (".pending-" + "b" * 32)
            os.link(unrelated, pending)
            with self.assertRaisesRegex(ValueError, "unrecognized pending"):
                acquire_wellness({"sleep": lambda _: self.fail("unexpected request")}, root, DAY, DAY)
            self.assertEqual(unrelated.stat().st_nlink, 2)
            self.assertTrue(pending.exists())

    def test_unsafe_pending_symlink_fails_without_mutation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            unrelated = root / "unrelated"
            unrelated.write_bytes(b"synthetic")
            pending = root / (".pending-" + "c" * 32)
            pending.symlink_to(unrelated)
            with self.assertRaisesRegex(ValueError, "invalid pending"):
                acquire_wellness({}, root, DAY, DAY)
            self.assertTrue(pending.is_symlink())
            self.assertEqual(unrelated.read_bytes(), b"synthetic")

    def test_directory_lock_rejects_overlapping_wellness_writer(self):
        with tempfile.TemporaryDirectory() as d:
            fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    acquire_wellness({"sleep": lambda _: self.fail("unexpected request")}, d, DAY, DAY)
            finally:
                os.close(fd)

    def test_payload_invalid_and_too_large_are_not_published(self):
        with tempfile.TemporaryDirectory() as d:
            with patch("cloud_wellness.MAX_JSON_BYTES", 16):
                rows = acquire_wellness({"sleep": lambda _: {"large": "synthetic"},
                                        "hrv": lambda _: float("nan")}, d, DAY, DAY)
            self.assertEqual(rows[0]["status"], "error")
            self.assertEqual(rows[1]["status"], "error")
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_missing_methods_are_unsupported(self):
        class PartialClient:
            def get_sleep_data(self, day):
                return {"example": 1}
        with tempfile.TemporaryDirectory() as d:
            rows = acquire_wellness(wellness_fetchers(PartialClient()), d, DAY, DAY)
            self.assertEqual(rows[0]["status"], "written")
            self.assertTrue(all(row["status"] == "unsupported" for row in rows[1:]))

    def test_specific_not_found_precedes_fatal_parent(self):
        class ConnectionError(Exception):
            pass
        class NotFound(ConnectionError):
            pass
        def absent(day):
            raise NotFound()
        with tempfile.TemporaryDirectory() as d:
            rows = acquire_wellness({"sleep": absent, "hrv": lambda _: {"ok": True}},
                                   d, DAY, DAY, fatal_errors=(ConnectionError,),
                                   unavailable_errors=(NotFound,))
            states = {r["metric"]: r["status"] for r in rows}
            self.assertEqual(states["sleep"], "unavailable")
            self.assertEqual(states["hrv"], "written")
