import hashlib
import importlib.util
import io
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import zipfile

from cloud_acquisition import (
    acquire, fit_crc, original_fit, validate_activity_fit,
)


def fit(body=b"abc", *, header_size=12):
    data = bytes([header_size, 0x20, 0, 0]) + len(body).to_bytes(4, "little") + b".FIT"
    if header_size == 14:
        data += fit_crc(data).to_bytes(2, "little")
    data += body
    data += fit_crc(data).to_bytes(2, "little")
    return data


def archive(*members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in members:
            z.writestr(name, data)
    return buf.getvalue()


def payload(body=b"abc"):
    # A dangerous element name never becomes a filesystem path.
    return archive(("../../activity.fit", fit(body)))


class Client:
    def __init__(self, activities=(1,)):
        self.activities = activities
        self.calls = []

    def get_activities(self, offset, limit):
        self.calls.append((offset, limit))
        return [{"activityId": n} for n in self.activities[offset:offset + limit]]


class CloudTests(unittest.TestCase):
    def test_idempotence_and_revision(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(acquire(Client(), d, lambda _: payload())["written"], 1)
            self.assertEqual(acquire(Client(), d, lambda _: payload())["written"], 0)
            self.assertEqual(acquire(Client(), d, lambda _: payload(b"xyz"))["written"], 1)
            self.assertEqual(len(list(Path(d).glob("*.fit"))), 2)
            for name in Path(d).glob("*.fit"):
                self.assertEqual(name.stat().st_mode & 0o777, 0o600)

    def test_incremental_skip_and_reconciliation(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []
            acquire(Client(), d, lambda _: payload())
            result = acquire(Client(), d, lambda aid: calls.append(aid) or payload(b"new"),
                             refresh_existing=False)
            self.assertEqual(calls, [])
            self.assertEqual(result["skipped"], 1)
            self.assertEqual(result["downloaded"], 0)
            result = acquire(Client(), d, lambda aid: calls.append(aid) or payload(b"new"),
                             refresh_existing=True)
            self.assertEqual(calls, [1])
            self.assertEqual(result["written"], 1)
            self.assertEqual(len(list(Path(d).glob("*.fit"))), 2)

    def test_failed_download_not_marked_seen(self):
        with tempfile.TemporaryDirectory() as d:
            def fail(_):
                raise RuntimeError("failed")
            with self.assertRaises(RuntimeError):
                acquire(Client(), d, fail, refresh_existing=False)
            self.assertFalse(list(Path(d).glob("*.fit")))
            self.assertEqual(acquire(Client(), d, lambda _: payload(),
                                     refresh_existing=False)["written"], 1)

    def test_corrupt_existing_not_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            acquire(Client(), d, lambda _: payload())
            target = next(Path(d).glob("*.fit"))
            target.write_bytes(fit(b"changed"))
            with self.assertRaisesRegex(ValueError, "artifact mismatch"):
                acquire(Client(), d, lambda _: payload(), refresh_existing=False)

    def test_bad_archive(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(zipfile.BadZipFile):
                acquire(Client(), d, lambda _: b"bad")
            self.assertFalse(list(Path(d).glob("*.fit")))
            self.assertFalse(list(Path(d).glob(".cloud-activity-part-*")))

    def test_multiple_fit_members_rejected(self):
        with self.assertRaisesRegex(ValueError, "one bounded FIT"):
            original_fit(archive(("one.fit", fit()), ("two.fit", fit())))

    def test_uncompressed_size_bound(self):
        large = archive(("one.fit", fit(b"x" * 4096)))
        with patch("cloud_acquisition.MAX_BYTES", 512):
            with self.assertRaisesRegex(ValueError, "one bounded FIT"):
                original_fit(large)

    def test_pagination_limit_and_duplicates(self):
        with tempfile.TemporaryDirectory() as d:
            client = Client((1, 1, 2, 3))
            result = acquire(client, d, lambda _: payload(), page_size=2, max_pages=2)
            self.assertTrue(result["page_limit_reached"])
            self.assertEqual(result["downloaded"], 3)
            self.assertEqual(client.calls, [(0, 2), (2, 2)])

    def test_budget_and_incremental_backlog(self):
        with tempfile.TemporaryDirectory() as d:
            result = acquire(Client((1, 2, 3)), d, lambda _: payload(), max_downloads=2,
                             refresh_existing=False)
            self.assertTrue(result["download_limit_reached"])
            self.assertEqual(result["written"], 2)
            result = acquire(Client((1, 2, 3)), d, lambda _: payload(), max_downloads=2,
                             refresh_existing=False)
            self.assertFalse(result["download_limit_reached"])
            self.assertEqual(result["skipped"], 2)
            self.assertEqual(result["written"], 1)

    def test_invalid_page_and_id(self):
        class BadClient:
            def get_activities(self, _, limit):
                return [{"activityId": 1}] * (limit + 1)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, "invalid activity page"):
                acquire(BadClient(), d, lambda _: payload())
            with self.assertRaisesRegex(ValueError, "invalid activity ID"):
                acquire(Client((True,)), d, lambda _: payload())
            self.assertFalse(list(Path(d).glob("*.fit")))

    def test_header(self):
        self.assertEqual(original_fit(payload())[8:12], b".FIT")
        valid = fit(header_size=14)
        self.assertEqual(original_fit(archive(("test.fit", valid))), valid)
        damaged = bytearray(valid)
        damaged[1] ^= 1
        damaged[-2:] = fit_crc(damaged[:-2]).to_bytes(2, "little")
        with self.assertRaisesRegex(ValueError, "header CRC"):
            original_fit(archive(("test.fit", damaged)))

    def test_crc_known_vector(self):
        self.assertEqual(fit_crc(b"123456789"), 0xBB3D)

    def test_corruption_rejected_even_with_valid_zip_crc(self):
        data = bytearray(original_fit(payload()))
        data[12] ^= 1
        with self.assertRaisesRegex(ValueError, "file CRC"):
            original_fit(archive(("activity.fit", data)))

    def test_owner_only_root_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            public = root / "public"
            public.mkdir(mode=0o755)
            public.chmod(0o755)  # independent of CI's restrictive umask
            with self.assertRaises(PermissionError):
                acquire(Client(), public, lambda _: payload())
            private = root / "private"
            private.mkdir(mode=0o700)
            linked = root / "linked"
            linked.symlink_to(private, target_is_directory=True)
            for candidate in (linked, linked / "child"):
                with self.assertRaises(OSError):
                    acquire(Client(), candidate, lambda _: payload())
            self.assertEqual(list(private.iterdir()), [])

    def test_staged_artifact_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            external = root / "original"
            external.write_bytes(fit())
            external.chmod(0o600)
            name = f"1-{hashlib.sha256(fit()).hexdigest()}.fit"
            (root / name).symlink_to(external)
            with self.assertRaises(OSError):
                acquire(Client(), root, lambda _: payload(), refresh_existing=False)
            self.assertEqual(external.read_bytes(), fit())

    def test_nonoverlapping_lock(self):
        with tempfile.TemporaryDirectory() as d:
            def download(_):
                with self.assertRaisesRegex(RuntimeError, "already running"):
                    acquire(Client(), d, lambda _: payload())
                return payload()
            self.assertEqual(acquire(Client(), d, download)["written"], 1)

    def test_crash_part_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            result = acquire(Client(), root, lambda _: payload())
            self.assertEqual(result["written"], 1)
            existing = next(root.glob("*.fit"))
            part = root / (".cloud-activity-part-" + "a" * 32)
            os.link(existing, part)
            self.assertEqual(existing.stat().st_nlink, 2)
            result = acquire(Client(), root, lambda _: payload(),
                             refresh_existing=False)
            self.assertEqual(result["skipped"], 1)
            self.assertFalse(part.exists())
            self.assertEqual(existing.stat().st_nlink, 1)

    def test_validator_failure_prevents_publication(self):
        def reject(_):
            raise ValueError("synthetic validator rejection")
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, "validator rejection"):
                acquire(Client(), d, lambda _: payload(), validate=reject)
            self.assertFalse(list(Path(d).glob("*.fit")))

    @unittest.skipUnless(importlib.util.find_spec("garmin_fit_sdk"), "FIT SDK not installed")
    def test_real_sdk_activity_type(self):
        # One minimal file_id definition and one data message (type enum 4).
        definition = bytes([0x40, 0, 0, 0, 0, 1, 0, 1, 0])
        with self.assertRaisesRegex(ValueError, "lacks coherent"):
            validate_activity_fit(fit(definition + bytes([0, 4])))
        with self.assertRaisesRegex(ValueError, "not an activity"):
            validate_activity_fit(fit(definition + bytes([0, 2])))
        def define(local, global_id, fields):
            return bytes([0x40 | local, 0, 0]) + struct.pack("<H", global_id) + bytes([len(fields)]) + b"".join(bytes(x) for x in fields)
        start = 946_771_200
        body = definition + bytes([0, 4])
        body += define(1, 18, [(253, 4, 0x86), (2, 4, 0x86), (5, 1, 0x00), (7, 4, 0x86), (8, 4, 0x86)])
        body += bytes([1]) + struct.pack("<IIBII", start + 600, start, 1, 600_000, 598_000)
        with self.assertRaisesRegex(ValueError, "lacks coherent"):
            validate_activity_fit(fit(body))
        body += define(2, 34, [(253, 4, 0x86), (1, 2, 0x84)])
        validate_activity_fit(fit(body + bytes([2]) + struct.pack("<IH", start + 600, 1)))
        with self.assertRaisesRegex(ValueError, "lacks coherent"):
            validate_activity_fit(fit(body + bytes([2]) + struct.pack("<IH", start + 600, 2)))

class IsolatedOriginalTests(unittest.TestCase):
    def test_export_rejections_dont_starve_later_valid_originals(self):
        class Missing(Exception):
            pass
        def download(aid):
            if aid == 2:
                return archive(("invalid.fit", b"not fit"))
            if aid == 3:
                raise Missing()
            return payload()
        with tempfile.TemporaryDirectory() as d:
            result = acquire(Client((1,2,3,4)), d, download,
                isolate_content_errors=True, unavailable_errors=(Missing,))
            self.assertEqual(result["written"], 2)
            self.assertEqual(result["rejected"], 2)
            self.assertEqual(result["rejected_invalid_original"], 1)
            self.assertEqual(result["rejected_missing_original"], 1)
            self.assertEqual(result["attempted"], 4)
            self.assertEqual(len(list(Path(d).glob("*.fit"))), 2)

    def test_html_response_and_provider_failure_remain_fatal(self):
        for bad in (b"<html>sign in</html>", RuntimeError("provider error")):
            seen = []
            def download(aid):
                seen.append(aid)
                if aid == 2:
                    if isinstance(bad, Exception):
                        raise bad
                    return bad
                return payload()
            with tempfile.TemporaryDirectory() as d:
                with self.assertRaises((zipfile.BadZipFile, RuntimeError)):
                    acquire(Client((1,2,3)), d, download, isolate_content_errors=True)
                self.assertEqual(seen,[1,2])

    def test_plain_original_fit_admitted_only_after_crc_validation(self):
        with tempfile.TemporaryDirectory() as d:
            result = acquire(Client((1,)), d, lambda aid: fit(), isolate_content_errors=True)
            self.assertEqual(result["written"],1)
