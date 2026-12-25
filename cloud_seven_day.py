"""Strict, offline-only validation of a private GORF pilot evidence ledger.

The ledger includes operator-copied runner status fields and explicit operator
attestations. Structural validation cannot authenticate their origin or prove
parity. This module never runs a service, reads health payloads, calls Garmin
or Drive, or permits production activation.
"""
import argparse
from collections import Counter
import datetime as dt
import json
import os
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


METRICS = frozenset((
    "sleep", "hrv", "resting_hr", "stress", "body_battery", "training",
    "training_readiness", "training_load", "vo2max",
))
PREREQUISITES = frozenset((
    "exact_build_checked", "exact_head_ci_passed", "runner_isolation_verified",
    "garmin_identity_verified", "drive_identity_verified", "native_backup_preserved",
    "private_mfa_and_token_restore_verified", "unattended_success_verified",
    "failure_and_recovery_verified", "rollback_verified",
    "coverage_limitations_accepted",
))
STAGES = frozenset(("activities", "wellness", "auth_session", "publish"))
TOP = frozenset(("version", "candidate_sha", "timezone", "start_date", "pilot_started_at",
                 "prerequisites", "days"))
DAY = frozenset(("date", "candidate_sha", "observed_kind", "runner_snapshot", "snapshot_at",
                 "audited_at", "native_success_at", "native_backup_verified",
                 "native_inventory_complete", "cloud_inventory_complete",
                 "native_activities", "cloud_activities", "paired_activities",
                 "accepted_native_only", "accepted_cloud_only", "scope_exceptions_reviewed",
                 "semantic_mismatches", "accepted_semantic_mismatches", "semantic_reviewed",
                 "unresolved_ambiguities", "unexplained_duplicates", "wellness",
                 "wellness_missingness_accepted", "readback_at", "expected_objects",
                 "readback_verified_objects"))
STAGE = frozenset(("last_attempt", "last_success", "status", "counts", "failures", "next_due"))
_SHA = re.compile(r"[0-9a-f]{40}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_NOW_MAX = 253402300799  # largest seconds value accepted by datetime on common POSIX
_MAX_BYTES = 128 * 1024


class InvalidLedger(ValueError):
    """Malformed private evidence (message contains only a fixed reason code)."""


def _exact_keys(value, expected):
    return isinstance(value, dict) and value.keys() == expected


def _count(value):
    return type(value) is int and 0 <= value <= 1_000_000


def _epoch(value):
    return type(value) is int and 0 < value <= _NOW_MAX


def _date(value):
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise InvalidLedger("invalid_calendar")
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise InvalidLedger("invalid_calendar") from None


def _sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _bounds(day, zone):
    try:
        tomorrow = day + dt.timedelta(days=1)
        start = int(dt.datetime.combine(day, dt.time.min, zone).timestamp())
        end = int(dt.datetime.combine(tomorrow, dt.time.min, zone).timestamp())
    except (ValueError, OverflowError, OSError):
        raise InvalidLedger("invalid_calendar") from None
    if not 0 < start < end:
        raise InvalidLedger("invalid_calendar")
    return start, end


def _aggregate_counts(counts):
    # Snapshot contains only runner-defined counters/boolean limits, never raw data.
    allowed = {
        "activities": {"written", "downloaded", "skipped", "listed", "pages",
                       "page_limit_reached", "download_limit_reached", "error"},
        "wellness": {"written", "unchanged", "unavailable", "unsupported", "error"},
        "auth_session": {"error"},
        "publish": {"verified", "uploaded", "matched", "pending", "error"},
    }
    return allowed


def _valid_stage(name, stage, start, end, snapshot_at):
    if not _exact_keys(stage, STAGE):
        return False
    success = stage["last_success"]
    status = stage["status"]
    accepted_status = ("completed", "bounded_window_completed") if name == "activities" else ("completed",)
    if (not _epoch(success) or not start <= success < end or success > snapshot_at
            or type(stage["last_attempt"]) is not int or stage["last_attempt"] != success
            or status not in accepted_status or type(stage["failures"]) is not int
            or stage["failures"] != 0 or not _epoch(stage["next_due"])
            or stage["next_due"] <= success):
        return False
    counts = stage["counts"]
    if not isinstance(counts, dict) or not counts.keys() <= _aggregate_counts(counts)[name]:
        return False
    for key, value in counts.items():
        if key in ("page_limit_reached", "download_limit_reached"):
            if type(value) is not bool:
                return False
        elif not _count(value):
            return False
    if counts.get("error", 0) or counts.get("download_limit_reached", False):
        return False
    if name == "activities":
        return (all(key in counts for key in ("written", "downloaded", "skipped", "page_limit_reached",
                                               "download_limit_reached"))
                and counts["written"] <= counts["downloaded"]
                and (status == "bounded_window_completed") == counts["page_limit_reached"])
    if name == "wellness":
        # A successful poll may include unavailable/unsupported metrics, but
        # not zero attempted metrics or no observed available payloads.
        return counts.get("written", 0) + counts.get("unchanged", 0) > 0
    if name == "publish":
        return (all(key in counts for key in ("verified", "uploaded", "matched", "pending"))
                and counts["pending"] == 0 and counts["uploaded"] <= counts["verified"]
                and counts["verified"] + counts["matched"] > 0)
    return True


def _daily_reasons(row, day, zone, expected_sha, now_s):
    errors = set()
    if not _exact_keys(row, DAY):
        return {"invalid_daily_schema"}
    if row["candidate_sha"] != expected_sha:
        errors.add("candidate_mismatch")
    start, end = _bounds(day, zone)
    if not (_epoch(row["snapshot_at"]) and start <= row["snapshot_at"] < end
            and row["snapshot_at"] <= now_s):
        errors.add("invalid_snapshot_time")
    snapshot = row["runner_snapshot"]
    if (not _exact_keys(snapshot, STAGES) or "invalid_snapshot_time" in errors
            or not all(_valid_stage(name, snapshot[name], start, end, row["snapshot_at"])
                       for name in STAGES)):
        errors.add("runner_snapshot_not_successful")
    else:
        # Publication must follow the captured acquisition and authenticated
        # completion, not be stale relative to a more recent acquisition.
        latest = max(snapshot[name]["last_success"] for name in STAGES - {"publish"})
        if snapshot["publish"]["last_success"] < latest:
            errors.add("publication_precedes_acquisition")
    if not (_epoch(row["audited_at"]) and end <= row["audited_at"] <= now_s):
        errors.add("day_not_audited_after_close")
    if not (_epoch(row["native_success_at"]) and start <= row["native_success_at"] < end
            and row["native_backup_verified"] is True):
        errors.add("native_not_verified")
    if row["native_inventory_complete"] is not True or row["cloud_inventory_complete"] is not True:
        errors.add("inventory_not_complete")
    numbers = ("native_activities", "cloud_activities", "paired_activities",
               "accepted_native_only", "accepted_cloud_only", "semantic_mismatches",
               "accepted_semantic_mismatches", "unresolved_ambiguities", "unexplained_duplicates")
    if not all(_count(row[key]) for key in numbers):
        errors.add("invalid_activity_counts")
    else:
        native, cloud, paired = (row[key] for key in numbers[:3])
        if row["observed_kind"] == "rest":
            if native or cloud or paired:
                errors.add("rest_conflicts_with_inventory")
        elif row["observed_kind"] == "activity":
            if not native or not cloud or not paired:
                errors.add("activity_has_no_paired_coverage")
        else:
            errors.add("unknown_day_kind")
        if (paired > min(native, cloud)
                or native - paired != row["accepted_native_only"]
                or cloud - paired != row["accepted_cloud_only"]):
            errors.add("unmatched_activities_unresolved")
        if ((row["accepted_native_only"] or row["accepted_cloud_only"])
                and row["scope_exceptions_reviewed"] is not True):
            errors.add("scope_exceptions_not_reviewed")
        if row["unresolved_ambiguities"] or row["unexplained_duplicates"]:
            errors.add("ambiguous_or_duplicate_activities")
        if (row["semantic_mismatches"] > paired
                or row["semantic_mismatches"] != row["accepted_semantic_mismatches"]
                or row["semantic_reviewed"] is not True):
            errors.add("semantic_review_incomplete")
    if type(row["scope_exceptions_reviewed"]) is not bool:
        errors.add("invalid_daily_schema")
    wellness = row["wellness"]
    if (not _exact_keys(wellness, METRICS)
            or any(value not in ("available", "unavailable", "unsupported") for value in wellness.values())
            or "available" not in wellness.values()):
        errors.add("wellness_missing_or_invalid")
    elif ("unavailable" in wellness.values() or "unsupported" in wellness.values()) and (
            row["wellness_missingness_accepted"] is not True):
        errors.add("wellness_missingness_unreviewed")
    if type(row["wellness_missingness_accepted"]) is not bool:
        errors.add("invalid_daily_schema")
    # The status counters are not a day-specific byte audit. Independently
    # read back the complete day-scoped expected objects after the day closes.
    if not (_epoch(row["readback_at"]) and _epoch(row["audited_at"])
            and end <= row["readback_at"] <= row["audited_at"] <= now_s
            and _count(row["expected_objects"]) and row["expected_objects"] > 0
            and _count(row["readback_verified_objects"])
            and row["readback_verified_objects"] == row["expected_objects"]):
        errors.add("daily_drive_readback_incomplete")
    # Unique activity coverage and at least one wellness artifact must be
    # included in expected objects, not omitted by declaring a smaller set.
    if ("invalid_activity_counts" not in errors and "wellness_missing_or_invalid" not in errors
            and _count(row["expected_objects"])
            and row["expected_objects"] < row["cloud_activities"]
            + sum(value == "available" for value in wellness.values())):
        errors.add("drive_inventory_under_scoped")
    return errors


def evaluate(ledger, expected_sha, *, now=None):
    """Return fixed-vocabulary aggregate state; no data dates, identities or values."""
    report = {
        "state": "incomplete",
        "days_required": 7,
        "days_accepted": 0,
        "operator_attestations_required": True,
        "runner_evidence_origin": "operator_supplied_local_snapshots",
        "authenticity_verified": False,
        "native_equivalence_proven": False,
        "release_authorized": False,
        "reason_counts": {},
    }
    reasons = Counter()

    def finish():
        report["reason_counts"] = dict(sorted(reasons.items()))
        if not reasons and report["days_accepted"] == 7:
            report["state"] = "local_evidence_complete"
        return report

    if not _sha(expected_sha) or not _exact_keys(ledger, TOP):
        reasons["invalid_ledger_schema"] += 1
        return finish()
    if type(ledger["version"]) is not int or ledger["version"] != 1:
        reasons["invalid_ledger_schema"] += 1
    if ledger["candidate_sha"] != expected_sha:
        reasons["candidate_mismatch"] += 1
    prerequisites = ledger["prerequisites"]
    if (not _exact_keys(prerequisites, PREREQUISITES)
            or any(value is not True for value in prerequisites.values())):
        reasons["prerequisites_incomplete"] += 1
    try:
        if (not isinstance(ledger["timezone"], str) or not ledger["timezone"]
                or len(ledger["timezone"]) > 100 or ledger["timezone"] == "localtime"):
            raise InvalidLedger("invalid_calendar")
        zone = ZoneInfo(ledger["timezone"])
        start = _date(ledger["start_date"])
        expected_days = tuple(start + dt.timedelta(days=offset) for offset in range(7))
        now = now if now is not None else dt.datetime.now(dt.timezone.utc)
        if not isinstance(now, dt.datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise InvalidLedger("invalid_calendar")
        now_s = int(now.timestamp())
        first, _ = _bounds(start, zone)
        _, last_end = _bounds(expected_days[-1], zone)
        if (not _epoch(ledger["pilot_started_at"]) or ledger["pilot_started_at"] > first):
            reasons["pilot_started_after_window"] += 1
        if last_end > now_s:
            reasons["window_not_completed"] += 1
    except (InvalidLedger, ZoneInfoNotFoundError, ValueError, OverflowError, OSError):
        reasons["invalid_calendar"] += 1
        return finish()
    rows = ledger["days"]
    if not isinstance(rows, list) or len(rows) > 14:
        reasons["invalid_daily_entries"] += 1
        return finish()
    by_day = {}
    conflicts = set()
    for row in rows:
        try:
            day = _date(row["date"]) if isinstance(row, dict) and "date" in row else None
        except InvalidLedger:
            day = None
        if day is None or day not in expected_days:
            reasons["entry_outside_window"] += 1
        elif day in by_day:
            conflicts.add(day)
            reasons["duplicate_daily_entry"] += 1
        else:
            by_day[day] = row
    for day in expected_days:
        if day not in by_day:
            reasons["missing_daily_entry"] += 1
            continue
        if day in conflicts:
            continue
        errors = _daily_reasons(by_day[day], day, zone, expected_sha, now_s)
        if errors:
            reasons.update(errors)
        else:
            report["days_accepted"] += 1
    return finish()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidLedger("duplicate_json_key")
        result[key] = value
    return result


def _invalid_constant(_):
    raise InvalidLedger("invalid_json")


def read_private_ledger(path):
    """Only read a private regular file; refuse unsafe paths and link redirects."""
    path = Path(path).expanduser()
    if not path.is_absolute() or path.resolve() != path:
        raise InvalidLedger("unsafe_ledger_path")
    for ancestor in path.parents:
        info = ancestor.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid())
                or (info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX))):
            raise InvalidLedger("unsafe_ledger_path")
    parent = path.parent.lstat()
    if parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        raise InvalidLedger("unsafe_ledger_path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > _MAX_BYTES):
            raise InvalidLedger("unsafe_ledger_file")
        raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise InvalidLedger("unsafe_ledger_file")
    return json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)


class _SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid qualification arguments.\n")


def main(argv=None):
    parser = _SafeParser(description=__doc__)
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--expect-sha", required=True)
    args = parser.parse_args(argv)
    try:
        report = evaluate(read_private_ledger(args.ledger), args.expect_sha)
    except (OSError, ValueError, RuntimeError, RecursionError, TypeError):
        # No private filenames, values, timestamps or upstream error messages.
        print(json.dumps({"state": "incomplete", "release_authorized": False,
                          "reason_counts": {"unreadable_or_invalid_ledger": 1}}))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0 if report["state"] == "local_evidence_complete" else 2


if __name__ == "__main__":
    raise SystemExit(main())
