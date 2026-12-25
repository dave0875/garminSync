"""Synthetic unit cases only; no health records, network or credentials."""
import copy
import datetime as dt
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
from zoneinfo import ZoneInfo

from cloud_seven_day import METRICS, PREREQUISITES, evaluate, main, read_private_ledger

SHA = "a" * 40
ZONE = ZoneInfo("America/New_York")
START = dt.date(2026, 3, 5)  # includes DST spring-forward day
NOW = dt.datetime(2026, 3, 13, 12, tzinfo=ZONE)


def epoch(day, hour):
    return int(dt.datetime.combine(day, dt.time(hour), ZONE).timestamp())


def stage(success, counts, status="completed"):
    return {"last_attempt": success, "last_success": success, "counts": counts,
            "status": status, "failures": 0, "next_due": success + 600}


def fixture():
    rows = []
    for offset in range(7):
        day = START + dt.timedelta(days=offset)
        next_day = day + dt.timedelta(days=1)
        active = offset != 3
        count = int(active)
        success = epoch(day, 20)
        rows.append({
            "date": day.isoformat(), "candidate_sha": SHA,
            "observed_kind": "activity" if active else "rest",
            "runner_snapshot": {
                "activities": stage(success, {"written": count, "downloaded": count, "skipped": 2,
                                               "page_limit_reached": True, "download_limit_reached": False},
                                    "bounded_window_completed"),
                "wellness": stage(success, {"written": 2, "unchanged": 7}),
                "auth_session": stage(success, {}),
                "publish": stage(success, {"verified": count + 2, "uploaded": count + 2,
                                           "matched": 7, "pending": 0}),
            },
            "snapshot_at": epoch(day, 21), "audited_at": epoch(next_day, 9),
            "native_success_at": success, "native_backup_verified": True,
            "native_inventory_complete": True, "cloud_inventory_complete": True,
            "native_activities": count, "cloud_activities": count, "paired_activities": count,
            "accepted_native_only": 0, "accepted_cloud_only": 0, "scope_exceptions_reviewed": False,
            "semantic_mismatches": 0, "accepted_semantic_mismatches": 0, "semantic_reviewed": True,
            "unresolved_ambiguities": 0, "unexplained_duplicates": 0,
            "wellness": {metric: "available" for metric in METRICS},
            "wellness_missingness_accepted": False,
            "readback_at": epoch(next_day, 8), "expected_objects": count + 9,
            "readback_verified_objects": count + 9,
        })
    return {"version": 1, "candidate_sha": SHA, "timezone": "America/New_York",
            "start_date": START.isoformat(), "pilot_started_at": epoch(START - dt.timedelta(days=1), 10),
            "prerequisites": dict.fromkeys(PREREQUISITES, True), "days": rows}


class SevenDayEvidenceTests(unittest.TestCase):
    def check(self, data, **kw):
        return evaluate(data, kw.get("sha", SHA), now=kw.get("now", NOW))

    def test_complete_dst_window_reports_non_authorizing_structural_result(self):
        result = self.check(fixture())
        self.assertEqual(result["state"], "local_evidence_complete")
        self.assertEqual(result["days_accepted"], 7)
        self.assertFalse(result["authenticity_verified"])
        self.assertFalse(result["native_equivalence_proven"])
        self.assertFalse(result["release_authorized"])
        self.assertEqual(result["reason_counts"], {})

    def test_candidate_sha_must_be_exact_and_prerequisites_literal_true(self):
        data = fixture()
        data["prerequisites"]["runner_isolation_verified"] = 1
        result = self.check(data, sha="b" * 40)
        self.assertEqual(result["state"], "incomplete")
        self.assertIn("candidate_mismatch", result["reason_counts"])
        self.assertIn("prerequisites_incomplete", result["reason_counts"])
        self.assertEqual(self.check(fixture(), sha="a" * 7)["state"], "incomplete")

    def test_duplicate_conflicting_out_of_window_and_missing_entries_rejected(self):
        data = fixture()
        duplicate = copy.deepcopy(data["days"][0])
        duplicate["observed_kind"] = "rest"
        row = data["days"][1]
        row["date"] = "2025-01-01"
        data["days"].append(duplicate)
        result = self.check(data)
        self.assertEqual(result["days_accepted"], 5)
        self.assertIn("duplicate_daily_entry", result["reason_counts"])
        self.assertIn("entry_outside_window", result["reason_counts"])
        self.assertIn("missing_daily_entry", result["reason_counts"])

    def test_current_calendar_day_not_complete_even_with_fabricated_audit_time(self):
        data = fixture()
        result = self.check(data, now=dt.datetime(2026, 3, 11, 23, 59, tzinfo=ZONE))
        self.assertEqual(result["state"], "incomplete")
        self.assertIn("window_not_completed", result["reason_counts"])

    def test_pilot_must_start_before_first_day(self):
        data = fixture()
        data["pilot_started_at"] = epoch(START, 1)
        self.assertIn("pilot_started_after_window", self.check(data)["reason_counts"])

    def test_rest_only_when_both_inventories_complete(self):
        data = fixture()
        data["days"][3]["cloud_inventory_complete"] = False
        result = self.check(data)
        self.assertIn("inventory_not_complete", result["reason_counts"])
        data = fixture()
        data["days"][0]["observed_kind"] = "rest"
        self.assertIn("rest_conflicts_with_inventory", self.check(data)["reason_counts"])

    def test_inactive_or_stale_native_and_runner_snapshots_fail(self):
        data = fixture()
        data["days"][0]["native_backup_verified"] = False
        snapshot = data["days"][1]["runner_snapshot"]
        snapshot["auth_session"]["last_success"] = epoch(START, 20)
        snapshot["auth_session"]["last_attempt"] = epoch(START, 20)
        result = self.check(data)
        self.assertIn("native_not_verified", result["reason_counts"])
        self.assertIn("runner_snapshot_not_successful", result["reason_counts"])

    def test_publication_must_follow_acquisition(self):
        data = fixture()
        stage_entry = data["days"][0]["runner_snapshot"]["publish"]
        stage_entry["last_success"] -= 60
        stage_entry["last_attempt"] -= 60
        self.assertIn("publication_precedes_acquisition", self.check(data)["reason_counts"])

    def test_download_limit_and_pending_publication_fail(self):
        data = fixture()
        data["days"][0]["runner_snapshot"]["activities"]["counts"]["download_limit_reached"] = True
        data["days"][1]["runner_snapshot"]["publish"]["counts"]["pending"] = 1
        self.assertEqual(self.check(data)["reason_counts"]["runner_snapshot_not_successful"], 2)

    def test_missing_ambiguity_semantic_review_and_duplicate_counts_fail(self):
        data = fixture()
        row = data["days"][0]
        row["unresolved_ambiguities"] = 1
        row["unexplained_duplicates"] = 1
        row["semantic_mismatches"] = 1
        row["native_activities"] = 2
        result = self.check(data)
        for reason in ("ambiguous_or_duplicate_activities", "semantic_review_incomplete",
                       "unmatched_activities_unresolved"):
            self.assertIn(reason, result["reason_counts"])

    def test_explained_scope_and_semantic_limitation_can_be_attested_but_not_authorized(self):
        data = fixture()
        row = data["days"][0]
        row["native_activities"] = 2
        row["accepted_native_only"] = 1
        row["scope_exceptions_reviewed"] = True
        row["semantic_mismatches"] = 1
        row["accepted_semantic_mismatches"] = 1
        result = self.check(data)
        self.assertEqual(result["state"], "local_evidence_complete")
        self.assertFalse(result["native_equivalence_proven"])
        self.assertFalse(result["release_authorized"])

    def test_wellness_explicit_missingness_and_positive_observation_required(self):
        data = fixture()
        row = data["days"][0]
        row["wellness"]["sleep"] = "unsupported"
        self.assertIn("wellness_missingness_unreviewed", self.check(data)["reason_counts"])
        row["wellness_missingness_accepted"] = True
        self.assertEqual(self.check(data)["state"], "local_evidence_complete")
        row["wellness"] = dict.fromkeys(METRICS, "unavailable")
        self.assertIn("wellness_missing_or_invalid", self.check(data)["reason_counts"])
        row["wellness"]["sleep"] = "error"
        self.assertIn("wellness_missing_or_invalid", self.check(data)["reason_counts"])

    def test_day_scoped_actual_readback_required_not_historical_metadata(self):
        data = fixture()
        data["days"][0]["readback_verified_objects"] -= 1
        data["days"][1]["expected_objects"] = 1
        data["days"][1]["readback_verified_objects"] = 1
        result = self.check(data)
        self.assertIn("daily_drive_readback_incomplete", result["reason_counts"])
        self.assertIn("drive_inventory_under_scoped", result["reason_counts"])

    def test_unknown_raw_data_and_invalid_types_do_not_leak(self):
        data = fixture()
        data["days"][0]["private_secret"] = "DO-NOT-EMIT"
        data["days"][1]["native_activities"] = True
        result = self.check(data)
        self.assertIn("invalid_daily_schema", result["reason_counts"])
        self.assertIn("invalid_activity_counts", result["reason_counts"])
        encoded = json.dumps(result)
        self.assertNotIn("DO-NOT-EMIT", encoded)
        self.assertNotIn(START.isoformat(), encoded)

    def test_read_private_file_and_reject_links_insecure_modes_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "evidence.json"
            path.write_text(json.dumps(fixture()))
            path.chmod(0o600)
            self.assertEqual(read_private_ledger(path)["candidate_sha"], SHA)
            linked = path.with_name("linked.json")
            linked.symlink_to(path)
            with self.assertRaises(ValueError):
                read_private_ledger(linked)
            linked.unlink()
            linked.hardlink_to(path)
            with self.assertRaises(ValueError):
                read_private_ledger(path)
            linked.unlink()
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                read_private_ledger(path)
            path.chmod(0o600)
            path.write_text('{"version":1,"version":1}')
            with self.assertRaises(ValueError):
                read_private_ledger(path)

    def test_cli_failure_does_not_emit_private_path_or_values(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "PRIVATE-SENSITIVE.json"
            path.write_text("PRIVATE-SENSITIVE")
            path.chmod(0o600)
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(["--ledger", str(path), "--expect-sha", SHA])
            self.assertEqual(code, 2)
            self.assertNotIn("PRIVATE-SENSITIVE", output.getvalue())
            self.assertFalse(json.loads(output.getvalue())["release_authorized"])


if __name__ == "__main__":
    unittest.main()
