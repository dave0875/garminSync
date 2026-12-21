"""Local-only FIT semantic diagnostics; never publishes, mutates, or reveals data.

A conservative one-to-one candidate is NOT a logical-activity deduplication
claim. Exact SHA-256 overlap remains definitive byte equivalence only. All
private identity fields, record values and fingerprints live in memory.
"""
import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path

from cloud_acquisition import _check_fit
from cloud_parity import _scan

# Deliberately bounded to operator-selected pilot snapshots, not full history.
MAX_FILES = 512
MAX_ENTRIES = 20_000
MAX_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_MESSAGES = 200_000

START_TOLERANCE_S = 2
DURATION_TOLERANCE_S = 2
DISTANCE_TOLERANCE_M = 2

# Compare SDK-scaled standard fields exactly, by position in the message series
# and timestamp. The whitelist is a documented scope, not all possible fields.
GROUPS = {
    "file_identity": ("file_id_mesgs", (
        "type", "manufacturer", "product", "serial_number", "time_created", "number",
    )),
    "session_summary": ("session_mesgs", (
        "start_time", "timestamp", "sport", "sub_sport", "total_elapsed_time",
        "total_timer_time", "total_distance",
    )),
    "record_timeline": ("record_mesgs", ("timestamp",)),
    "gps": ("record_mesgs", ("position_lat", "position_long", "altitude", "enhanced_altitude")),
    "heart_rate": ("record_mesgs", ("heart_rate",)),
    "running_dynamics": ("record_mesgs", (
        "cadence", "fractional_cadence", "vertical_oscillation", "stance_time",
        "stance_time_percent", "stance_time_balance", "vertical_ratio", "step_length",
        "left_right_balance",
    )),
    "power_and_motion": ("record_mesgs", (
        "power", "speed", "enhanced_speed", "distance", "accumulated_power",
    )),
    "device_metadata": ("device_info_mesgs", (
        "manufacturer", "product", "device_type", "source_type", "serial_number",
        "ant_device_number", "ant_transmission_type",
    )),
}


def _canonical(value):
    """Normalize SDK types without stringifying arbitrary objects/exceptions."""
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timezone required")
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    if isinstance(value, bytes):
        return {"bytes": value.hex()}
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("nonfinite value")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise ValueError("unsupported decoded value")


def _json(value):
    return json.dumps(_canonical(value), separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value if value >= 0 else None


@dataclass(frozen=True)
class Coverage:
    samples: int
    fields: int
    presence: bytes
    values: bytes
    uncertain: bool = False


class Accumulator:
    """Bound retained memory by keeping only counters and running hashes."""
    def __init__(self):
        self.samples = self.fields = 0
        self.presence = hashlib.sha256()
        self.values = hashlib.sha256()

    def add(self, location, timestamp, field_values):
        present = [(key, value) for key, value in field_values if value is not None]
        if not present:
            return
        self.samples += 1
        self.fields += len(present)
        self.presence.update(_json([location, timestamp, [key for key, _ in present]]) + b"\n")
        self.values.update(_json([location, timestamp, present]) + b"\n")

    def finish(self, uncertain=False):
        return Coverage(self.samples, self.fields, self.presence.digest(), self.values.digest(),
                        uncertain)


def _series(messages, message_type, fields):
    acc = Accumulator()
    for index, row in enumerate(messages.get(message_type, [])):
        acc.add(index, row.get("timestamp"), [(field, row.get(field)) for field in fields])
    # Missing record timestamps mean the sample alignment is not established.
    uncertain = (message_type == "record_mesgs" and any(
        not isinstance(row.get("timestamp"), datetime) or row["timestamp"].tzinfo is None
        or row["timestamp"].utcoffset() is None
        for row in messages.get(message_type, [])
    ))
    return acc.finish(uncertain)


def _developer(messages, references):
    """Resolve file-local developer indexes through stable descriptor metadata.

    The SDK can skip unknown definitions and doesn't scale all developer values;
    only successfully decoded raw values and their descriptors are compared.
    Missing or ambiguous descriptors make this coverage uncertain, not equal.
    """
    identities, descriptions, seen_descriptions = {}, {}, set()
    uncertain = False
    for row in messages.get("developer_data_id_mesgs", []):
        index = row.get("developer_data_index")
        stable_id = row.get("application_id") or row.get("developer_id")
        if index is None or not stable_id or index in identities:
            uncertain = True
            continue
        identities[index] = _json([stable_id, row.get("developer_id"), row.get("manufacturer_id"),
                                   row.get("application_version")]).decode("ascii")
    for row in messages.get("field_description_mesgs", []):
        index = row.get("developer_data_index")
        number = row.get("field_definition_number")
        key = row.get("key")
        if index not in identities or number is None or key is None or key in descriptions:
            uncertain = True
            continue
        if (index, number) in seen_descriptions:
            uncertain = True
            continue
        seen_descriptions.add((index, number))
        # Compare all decoded description metadata, except per-file indexes.
        descriptor = _json([identities[index], number, sorted(
            ((str(k), v) for k, v in row.items() if k not in ("key", "developer_data_index")),
            key=lambda item: item[0],
        )]).decode("ascii")
        if descriptor in descriptions.values():
            uncertain = True
        descriptions[key] = descriptor
    if not set(references).issubset(seen_descriptions):
        uncertain = True
    acc = Accumulator()
    seen_keys = set()
    for message_type, rows in sorted(messages.items(), key=lambda item: str(item[0])):
        for index, row in enumerate(rows):
            developer_fields = row.get("developer_fields")
            if not developer_fields:
                continue
            if not isinstance(developer_fields, dict):
                uncertain = True
                continue
            values = []
            for key, value in developer_fields.items():
                if key not in descriptions:
                    uncertain = True
                    continue
                if value is not None:
                    seen_keys.add(key)
                    values.append((descriptions[key], value))
            acc.add([str(message_type), index], row.get("timestamp"), sorted(values, key=lambda row: row[0]))
    # Declared-but-undecoded fields are not proof of equal coverage.
    if set(descriptions) - seen_keys or (identities and not descriptions):
        uncertain = True
    return acc.finish(uncertain)


@dataclass(frozen=True, repr=False)
class FitSummary:
    start: datetime | None
    sport: str | int | None
    sub_sport: str | int | None
    elapsed: float | None
    duration: float | None
    distance: float | None
    serial: int | None
    groups: dict
    unknown_messages: bool

    @property
    def candidate_ready(self):
        return all(value is not None for value in (self.start, self.sport, self.elapsed,
                                                    self.duration, self.distance))


def summarize_messages(messages, references=()):
    ids = messages.get("file_id_mesgs", [])
    if len(ids) != 1 or ids[0].get("type") not in ("activity", 4):
        raise ValueError("not an activity FIT")
    sessions = messages.get("session_mesgs", [])
    # A multi-session activity cannot be paired safely with this single-session
    # heuristic. Exact byte evidence is preserved separately by the scan.
    row = sessions[0] if len(sessions) == 1 else {}
    start = row.get("start_time")
    if not isinstance(start, datetime) or start.tzinfo is None or start.utcoffset() is None:
        start = None
    groups = {name: _series(messages, message_type, fields)
              for name, (message_type, fields) in GROUPS.items()}
    groups["developer_fields"] = _developer(messages, references)
    return FitSummary(start, row.get("sport"), row.get("sub_sport"),
                      _number(row.get("total_elapsed_time")), _number(row.get("total_timer_time")),
                      _number(row.get("total_distance")), ids[0].get("serial_number"), groups,
                      any(isinstance(key, int) or str(key).isdecimal() for key in messages))


def decode_fit(data):
    """Strict FIT CRC/length check, then bounded official SDK decode."""
    from garmin_fit_sdk import Decoder, Stream

    _check_fit(data)
    count = 0
    references = set()

    def on_message(_number, _message):
        nonlocal count
        count += 1
        if count > MAX_MESSAGES:
            raise ValueError("message limit")

    def on_definition(definition):
        for field in definition.get("developer_field_defs", []):
            references.add((field.get("developer_data_index"), field.get("field_definition_number")))

    stream = Stream.from_byte_array(bytearray(data))
    try:
        messages, errors = Decoder(stream).read(mesg_listener=on_message,
                                                 mesg_definition_listener=on_definition)
    finally:
        stream.close()
    if errors:
        raise ValueError("SDK decode incomplete")
    return summarize_messages(messages, references)


def is_candidate(a, b):
    return (a.candidate_ready and b.candidate_ready and a.sport == b.sport
            and a.sub_sport == b.sub_sport
            and (a.serial is None or b.serial is None or a.serial == b.serial)
            and abs((a.start - b.start).total_seconds()) <= START_TOLERANCE_S
            and abs(a.elapsed - b.elapsed) <= DURATION_TOLERANCE_S
            and abs(a.duration - b.duration) <= DURATION_TOLERANCE_S
            and abs(a.distance - b.distance) <= DISTANCE_TOLERANCE_M)


def compare_coverage(a, b):
    if a.uncertain or b.uncertain:
        return "not_comparable"
    if not a.samples and not b.samples:
        return "both_absent"
    if not a.samples:
        return "cloud_only"
    if not b.samples:
        return "native_only"
    if a.samples != b.samples or a.fields != b.fields:
        return "sample_or_field_count_differs"
    if a.presence != b.presence:
        return "alignment_or_presence_differs"
    if a.values != b.values:
        return "decoded_values_differ"
    return "observed_values_match"


def match_inventories(native, cloud):
    """Return counts only. Never resolve ambiguous graph edges or revisions."""
    n, c = native.decoded, cloud.decoded
    valid_n = {h: s for h, s in n.items() if s is not None}
    valid_c = {h: s for h, s in c.items() if s is not None}
    exact = valid_n.keys() & valid_c.keys()
    # Include exact-overlap contents in the candidate graph so an alternate
    # revision that resembles an exact match is never silently paired elsewhere.
    edges_n = {h: {k for k, b in valid_c.items() if is_candidate(a, b)}
               for h, a in valid_n.items()}
    edges_c = {h: set() for h in valid_c}
    for h, neighbors in edges_n.items():
        for k in neighbors:
            edges_c[k].add(h)
    candidates = []
    for h, neighbors in edges_n.items():
        if h in exact or len(neighbors) != 1:
            continue
        k = next(iter(neighbors))
        if k not in exact and edges_c[k] == {h}:
            candidates.append((h, k))
    # Pairing is based on private evidence only; output is order-independent.
    counts = {name: Counter() for name in (*GROUPS, "developer_fields")}
    candidate_counts = Counter()
    for h, k in [(h, h) for h in exact] + candidates:
        a, b = valid_n[h], valid_c[k]
        outcomes = {name: compare_coverage(a.groups[name], b.groups[name]) for name in counts}
        for name, result in outcomes.items():
            counts[name][result] += 1
        if h == k:
            continue  # exact bytes are stronger than a selected-field comparison
        if (a.unknown_messages or b.unknown_messages
                or outcomes["record_timeline"] != "observed_values_match"
                or "not_comparable" in outcomes.values()):
            candidate_counts["partial_or_uncomparable"] += 1
        elif all(x in ("observed_values_match", "both_absent") for x in outcomes.values()):
            candidate_counts["selected_observed_fields_match"] += 1
        else:
            candidate_counts["observed_differences"] += 1
    paired_n = exact | {h for h, _ in candidates}
    paired_c = exact | {k for _, k in candidates}
    unmatched_n = valid_n.keys() - paired_n
    unmatched_c = valid_c.keys() - paired_c
    revision_ids = sum(len(hashes) > 1 for hashes in cloud.by_id.values())
    cross_ids = sum(count > 1 for count in Counter(h for hashes in cloud.by_id.values() for h in hashes).values())
    return {
        "exact_byte_matches_decoded": len(exact),
        "exact_byte_matches_all": len(native.counts.keys() & cloud.counts.keys()),
        "unique_semantic_candidates": len(candidates),
        "candidate_field_outcomes": dict(sorted(candidate_counts.items())),
        "unpaired_native_contents": len(unmatched_n),
        "unpaired_cloud_contents": len(unmatched_c),
        "unresolved_candidate_native_contents": sum(bool(edges_n[h]) for h in unmatched_n),
        "unresolved_candidate_cloud_contents": sum(bool(edges_c[h]) for h in unmatched_c),
        "native_without_usable_candidate_summary": sum(not s.candidate_ready for s in valid_n.values()),
        "cloud_without_usable_candidate_summary": sum(not s.candidate_ready for s in valid_c.values()),
        "native_unknown_message_contents": sum(s.unknown_messages for s in valid_n.values()),
        "cloud_unknown_message_contents": sum(s.unknown_messages for s in valid_c.values()),
        "cloud_ids_with_multiple_revisions": revision_ids,
        "contents_referenced_by_multiple_cloud_ids": cross_ids,
        "field_comparison_pair_counts": {name: dict(sorted(outcomes.items())) for name, outcomes in counts.items()},
    }


def compare(native_dir, cloud_dir, *, summarize=decode_fit):
    native_dir, cloud_dir = Path(native_dir), Path(cloud_dir)
    try:
        n, c = native_dir.resolve(), cloud_dir.resolve()
        if n == c or n in c.parents or c in n.parents:
            return {"status": "incomplete", "reason": "overlapping_inputs"}
        # Refuse symlink ancestors, not just leaf directories.
        if (native_dir.absolute() != n or cloud_dir.absolute() != c):
            return {"status": "incomplete", "reason": "untrusted_paths"}
    except (OSError, RuntimeError):
        return {"status": "incomplete", "reason": "unresolvable_inputs"}
    bounds = dict(summarize=summarize, max_files=MAX_FILES, max_entries=MAX_ENTRIES,
                  max_bytes=MAX_BYTES, total_bytes=MAX_TOTAL_BYTES)
    native = _scan(n, **bounds)
    cloud = _scan(c, cloud=True, **bounds)
    result = match_inventories(native, cloud)
    # Exit success only for complete observed byte matches, never for a fuzzy
    # pairing, revisions, unknown or incomplete decoder coverage.
    if (native.errors or cloud.errors or not native.counts or not cloud.counts
            or result["native_without_usable_candidate_summary"]
            or result["cloud_without_usable_candidate_summary"]
            or result["native_unknown_message_contents"]
            or result["cloud_unknown_message_contents"]
            or any(outcomes.get("not_comparable") for outcomes in result["field_comparison_pair_counts"].values())):
        status = "incomplete"
    elif (result["unique_semantic_candidates"] or result["unpaired_native_contents"]
          or result["unpaired_cloud_contents"] or result["cloud_ids_with_multiple_revisions"]
          or result["contents_referenced_by_multiple_cloud_ids"]):
        status = "review_required"
    else:
        status = "all_observed_bytes_match"
    return {"status": status, "scope": "selected_activity_fit_fields_only",
            "identity": "not_verified", "calendar_coverage": "not_verified",
            "wellness_parity": "not_evaluated", "drive_publication": "not_verified",
            "seven_day_acceptance": "not_verified", "revision_selection": "none_all_preserved",
            "native": native.summary(), "cloud": cloud.summary(), **result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", required=True, type=Path)
    parser.add_argument("--cloud", required=True, type=Path)
    args = parser.parse_args(argv)
    report = compare(args.native, args.cloud)
    print(json.dumps(report, sort_keys=True, indent=2))
    return {"all_observed_bytes_match": 0, "review_required": 1, "incomplete": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
