import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

from cloud_acquisition import fit_crc
from cloud_semantic_parity import compare, compare_coverage, decode_fit, main, summarize_messages


START = datetime(2020, 1, 1, tzinfo=timezone.utc)


def summary(*, shift=0, sport="running", distance=1000, heart_rate=123,
            serial=777, developer_index=2, developer_key=0, developer=True,
            developer_units="W", unknown_developer=False, no_session=False):
    start = START + timedelta(seconds=shift)
    messages = {
        "file_id_mesgs": [{"type": "activity", "serial_number": serial}],
        "session_mesgs": [] if no_session else [{"start_time": start, "sport": sport,
            "sub_sport": "generic", "total_elapsed_time": 600.0, "total_timer_time": 598.0,
            "total_distance": distance}],
        "record_mesgs": [{"timestamp": start, "position_lat": 1539, "position_long": 1800,
                          "heart_rate": heart_rate, "stance_time": 200.0, "power": 290}],
    }
    if developer:
        messages["developer_data_id_mesgs"] = [{"developer_data_index": developer_index,
                                                "application_id": list(range(16))}]
        messages["field_description_mesgs"] = [{"developer_data_index": developer_index,
            "field_definition_number": 5, "field_name": "synthetic_field", "units": developer_units,
            "key": developer_key}]
        messages["record_mesgs"][0]["developer_fields"] = {99 if unknown_developer else developer_key: 1234}
    return summarize_messages(messages)


def synthetic_fit(*, header_size=12, heart_rate=123):
    """Real FIT file specification, with fabricated fields/CRC; no user data."""
    def definition(local, global_number, fields):
        return (bytes([0x40 | local, 0, 0]) + struct.pack("<H", global_number)
                + bytes([len(fields)]) + b"".join(bytes(field) for field in fields))
    # FIT date_time seconds from 1989-12-31; UTC in pinned SDK.
    start = 946_771_200
    body = definition(0, 0, [(0, 1, 0x00)]) + bytes([0, 4])
    body += definition(1, 20, [(253, 4, 0x86), (0, 4, 0x85), (1, 4, 0x85),
                               (3, 1, 0x02), (4, 1, 0x02), (7, 2, 0x84)])
    body += bytes([1]) + struct.pack("<IiiBBH", start, 123, 456, heart_rate, 70, 230)
    body += definition(2, 18, [(253, 4, 0x86), (2, 4, 0x86), (5, 1, 0x00),
                               (6, 1, 0x00), (7, 4, 0x86), (8, 4, 0x86), (9, 4, 0x86)])
    body += bytes([2]) + struct.pack("<IIBBIII", start + 600, start, 1, 0, 600_000, 598_000, 100_000)
    data = bytes([header_size, 0x20, 0, 0]) + struct.pack("<I", len(body)) + b".FIT"
    if header_size == 14:
        data += struct.pack("<H", fit_crc(data))
    data += body
    return data + struct.pack("<H", fit_crc(data))


class SemanticTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.native = self.root / "native"
        self.cloud = self.root / "cloud"
        self.native.mkdir()
        self.cloud.mkdir()
        self.summaries = {}

    def add(self, source, data, model=None, aid=1):
        directory = self.native if source == "native" else self.cloud
        name = (data.hex() + ".fit" if source == "native"
                else f"{aid}-{hashlib.sha256(data).hexdigest()}.fit")
        (directory / name).write_bytes(data)
        if model is not None:
            self.summaries[data] = model

    def report(self):
        return compare(self.native, self.cloud, summarize=lambda data: self.summaries[bytes(data)])

    def test_unique_candidate_selected_fields_match_not_auto_acceptance(self):
        self.add("native", b"one", summary())
        self.add("cloud", b"two", summary(developer_index=9, developer_key=7))
        report = self.report()
        self.assertEqual(report["status"], "review_required")
        self.assertEqual(report["unique_semantic_candidates"], 1)
        self.assertEqual(report["candidate_field_outcomes"], {"selected_observed_fields_match": 1})
        self.assertEqual(report["field_comparison_pair_counts"]["developer_fields"], {"observed_values_match": 1})
        self.assertEqual(report["identity"], "not_verified")
        self.assertEqual(report["seven_day_acceptance"], "not_verified")

    def test_changed_hr_and_developer_units_visible(self):
        self.add("native", b"one", summary())
        self.add("cloud", b"two", summary(heart_rate=130, developer_units="kW"))
        report = self.report()
        self.assertEqual(report["candidate_field_outcomes"], {"observed_differences": 1})
        self.assertEqual(report["field_comparison_pair_counts"]["heart_rate"], {"decoded_values_differ": 1})
        self.assertEqual(report["field_comparison_pair_counts"]["developer_fields"], {"alignment_or_presence_differs": 1})

    def test_field_missingness_not_equality(self):
        self.add("native", b"one", summary())
        self.add("cloud", b"two", summary(heart_rate=None, developer=False))
        report = self.report()
        self.assertEqual(report["field_comparison_pair_counts"]["heart_rate"], {"native_only": 1})
        self.assertEqual(report["field_comparison_pair_counts"]["developer_fields"], {"native_only": 1})

    def test_unknown_developer_data_incomplete(self):
        self.add("native", b"one", summary())
        self.add("cloud", b"two", summary(unknown_developer=True))
        report = self.report()
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["field_comparison_pair_counts"]["developer_fields"], {"not_comparable": 1})

    def test_two_nearby_cloud_revisions_are_ambiguous(self):
        self.add("native", b"one", summary())
        self.add("cloud", b"two", summary(shift=1))
        self.add("cloud", b"three", summary(shift=-1))
        report = self.report()
        self.assertEqual(report["unique_semantic_candidates"], 0)
        self.assertEqual(report["unresolved_candidate_native_contents"], 1)
        self.assertEqual(report["unresolved_candidate_cloud_contents"], 2)
        self.assertEqual(report["cloud_ids_with_multiple_revisions"], 1)
        self.assertEqual(len(list(self.cloud.glob("*.fit"))), 2)

    def test_reverse_ambiguity_does_not_choose_closer_candidate(self):
        self.add("native", b"one", summary())
        self.add("native", b"two", summary(shift=1))
        self.add("cloud", b"three", summary())
        report = self.report()
        self.assertEqual(report["unique_semantic_candidates"], 0)
        self.assertEqual(report["unresolved_candidate_native_contents"], 2)

    def test_conflicting_identity_or_time_not_paired(self):
        self.add("native", b"one", summary())
        self.add("cloud", b"two", summary(sport="cycling"), aid=1)
        self.add("cloud", b"three", summary(shift=4), aid=2)
        self.add("cloud", b"four", summary(serial=999), aid=3)
        self.add("cloud", b"five", summary(distance=1010), aid=4)
        report = self.report()
        self.assertEqual(report["unique_semantic_candidates"], 0)
        self.assertEqual(report["unresolved_candidate_native_contents"], 0)
        self.assertEqual(report["unpaired_cloud_contents"], 4)

    def test_exact_matches_block_conflicting_fuzzy_candidates(self):
        self.add("native", b"one", summary())
        self.add("native", b"two", summary(shift=1))
        self.add("cloud", b"one", summary(), aid=1)
        self.add("cloud", b"three", summary(shift=1), aid=2)
        report = self.report()
        self.assertEqual(report["exact_byte_matches_decoded"], 1)
        self.assertEqual(report["unique_semantic_candidates"], 0)
        self.assertEqual(report["status"], "review_required")

    def test_invalid_decode_despite_identical_bytes_incomplete(self):
        self.add("native", b"bad")
        self.add("cloud", b"bad")
        report = self.report()
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["exact_byte_matches_all"], 1)
        self.assertEqual(report["exact_byte_matches_decoded"], 0)
        self.assertEqual(report["native"]["errors"], {"semantic_decode_failed": 1})

    def test_missing_session_cannot_establish_semantic_parity(self):
        self.add("native", b"one", summary(no_session=True))
        self.add("cloud", b"one", summary(no_session=True))
        report = self.report()
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["exact_byte_matches_decoded"], 1)
        self.assertEqual(report["native_without_usable_candidate_summary"], 1)

    def test_duplicate_cloud_id_references_review_even_if_bytes_match(self):
        self.add("native", b"one", summary())
        self.add("cloud", b"one", summary(), aid=1)
        self.add("cloud", b"one", summary(), aid=2)
        report = self.report()
        self.assertEqual(report["status"], "review_required")
        self.assertEqual(report["contents_referenced_by_multiple_cloud_ids"], 1)

    def test_real_sdk_same_bytes_match_and_different_header_requires_review(self):
        original = synthetic_fit()
        self.add("native", original)
        self.add("cloud", original)
        report = compare(self.native, self.cloud)
        self.assertEqual(report["status"], "all_observed_bytes_match")
        self.assertEqual(report["field_comparison_pair_counts"]["gps"], {"observed_values_match": 1})
        next(self.cloud.glob("*.fit")).unlink()
        self.add("cloud", synthetic_fit(header_size=14))
        report = compare(self.native, self.cloud)
        self.assertEqual(report["status"], "review_required")
        self.assertEqual(report["candidate_field_outcomes"], {"selected_observed_fields_match": 1})
        self.assertEqual(report["field_comparison_pair_counts"]["developer_fields"], {"both_absent": 1})

    def test_real_sdk_cli_never_outputs_source_values_or_paths(self):
        original = synthetic_fit()
        self.add("native", original)
        revised = synthetic_fit(heart_rate=129)
        self.add("cloud", revised, aid=987654321)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["--native", str(self.native), "--cloud", str(self.cloud)])
        self.assertEqual(code, 1)
        report = json.loads(output.getvalue())
        self.assertEqual(report["field_comparison_pair_counts"]["heart_rate"], {"decoded_values_differ": 1})
        for private in (str(self.root), str(decode_fit(original).start), "987654321",
                        hashlib.sha256(original).hexdigest(), hashlib.sha256(revised).hexdigest(),
                        "946771200"):
            self.assertNotIn(private, output.getvalue())


if __name__ == "__main__":
    unittest.main()
