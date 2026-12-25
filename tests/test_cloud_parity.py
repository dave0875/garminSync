import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from cloud_parity import compare, main


class ParityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.native = self.root / "native"
        self.cloud = self.root / "cloud"
        self.native.mkdir()
        self.cloud.mkdir()

    def native_file(self, data, name="activity.fit"):
        path = self.native / name
        path.write_bytes(data)
        return path

    def cloud_file(self, data, aid=1, claimed=None):
        path = self.cloud / f"{aid}-{claimed or hashlib.sha256(data).hexdigest()}.fit"
        path.write_bytes(data)
        return path

    def test_exact_bytes_and_native_duplicate(self):
        self.native_file(b"synthetic", "one.fit")
        self.native_file(b"synthetic", "two.FIT")
        self.cloud_file(b"synthetic")
        report = compare(self.native, self.cloud)
        self.assertEqual(report["status"], "all_observed_bytes_match")
        self.assertEqual(report["native"]["duplicate_files"], 1)
        self.assertEqual(report["overlap"]["matching_unique_contents"], 1)
        self.assertEqual(report["seven_day_acceptance"], "not_verified")

    def test_revision_preservation_and_unmatched_content(self):
        self.native_file(b"revision1")
        first = self.cloud_file(b"revision1", 3)
        second = self.cloud_file(b"revision2", 3)
        report = compare(self.native, self.cloud)
        self.assertEqual(report["status"], "differences_detected")
        self.assertEqual(report["cloud"]["ids_with_multiple_revisions"], 1)
        self.assertEqual(report["cloud"]["ids_with_matching_and_unmatched_revisions"], 1)
        self.assertEqual(report["overlap"]["cloud_only_unique_contents"], 1)
        self.assertEqual(first.read_bytes(), b"revision1")
        self.assertEqual(second.read_bytes(), b"revision2")

    def test_multiple_ids_same_content_ambiguous(self):
        self.native_file(b"same")
        self.cloud_file(b"same", 5)
        self.cloud_file(b"same", 8)
        report = compare(self.native, self.cloud)
        self.assertEqual(report["status"], "differences_detected")
        self.assertEqual(report["cloud"]["contents_referenced_by_multiple_ids"], 1)

    def test_tampered_cloud_artifact_incomplete(self):
        self.native_file(b"synthetic")
        self.cloud_file(b"synthetic")
        self.cloud_file(b"wrong", 2, "0" * 64)
        report = compare(self.native, self.cloud)
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["cloud"]["errors"]["cloud_hash_mismatch"], 1)
        self.assertEqual(report["overlap"]["matching_unique_contents"], 1)

    def test_empty_and_missing_not_equivalence(self):
        report = compare(self.native, self.cloud)
        self.assertEqual(report["status"], "incomplete")
        self.assertTrue(report["missingness"]["native_empty_or_unavailable"])
        report = compare(self.native, self.cloud / "missing")
        self.assertEqual(report["cloud"]["errors"]["root_unavailable"], 1)

    def test_distinct_sources_required(self):
        report = compare(self.native, self.native)
        self.assertEqual(report["reason"], "overlapping_inputs")
        nested = self.native / "nested"
        nested.mkdir()
        self.assertEqual(compare(self.native, nested)["reason"], "overlapping_inputs")

    def test_symlink_rejected_without_reading_referenced_file(self):
        outside = self.root / "outside.fit"
        outside.write_bytes(b"secret")
        (self.native / "bad.fit").symlink_to(outside)
        (self.native / "dir").symlink_to(self.cloud, target_is_directory=True)
        self.cloud_file(b"secret")
        report = compare(self.native, self.cloud)
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["native"]["hashed_files"], 0)
        self.assertEqual(report["native"]["errors"]["not_regular"], 1)
        self.assertEqual(report["native"]["errors"]["unsafe_directory"], 1)

    def test_invalid_name_and_native_only(self):
        self.native_file(b"one")
        (self.cloud / "invalid.fit").write_bytes(b"one")
        self.cloud_file(b"two")
        report = compare(self.native, self.cloud)
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["cloud"]["errors"]["invalid_cloud_name"], 1)
        self.assertEqual(report["overlap"]["native_only_unique_contents"], 1)
        self.assertEqual(report["cloud"]["ids_without_native_match"], 1)

    def test_cli_outputs_aggregate_only(self):
        data = b"synthetic-private"
        self.native_file(data, "private-name.fit")
        self.cloud_file(data, 654321987)
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            code = main(["--native", str(self.native), "--cloud", str(self.cloud)])
        self.assertEqual(code, 0)
        output = stream.getvalue()
        self.assertEqual(json.loads(output)["status"], "all_observed_bytes_match")
        for private in (str(self.root), "private-name", data.decode(),
                        "654321987", hashlib.sha256(data).hexdigest()):
            self.assertNotIn(private, output)

    def test_unmatched_content_cli_exit(self):
        self.native_file(b"one")
        self.cloud_file(b"two")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--native", str(self.native), "--cloud", str(self.cloud)]), 1)


if __name__ == "__main__":
    unittest.main()
