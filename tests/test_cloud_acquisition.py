import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from cloud_acquisition import acquire, original_fit, fit_crc

def payload(body=b"abc"):
    data = bytes([12, 0, 0, 0]) + len(body).to_bytes(4, "little") + b".FIT" + body
    data += fit_crc(data).to_bytes(2, "little")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../../activity.fit", data)
    return buf.getvalue()

class Client:
    def get_activities(self, offset, limit):
        return [{"activityId": 1}] if offset == 0 else []

class CloudTests(unittest.TestCase):
    def test_idempotence_and_revision(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(acquire(Client(), d, lambda _: payload())["written"], 1)
            self.assertEqual(acquire(Client(), d, lambda _: payload())["written"], 0)
            self.assertEqual(acquire(Client(), d, lambda _: payload(b"xyz"))["written"], 1)
            self.assertEqual(len(list(Path(d).glob("*.fit"))), 2)
    def test_bad_archive(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(zipfile.BadZipFile):
                acquire(Client(), d, lambda _: b"bad")
            self.assertEqual(list(Path(d).iterdir()), [])
    def test_pagination_limit(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(acquire(Client(), d, lambda _: payload(), page_size=1, max_pages=1)["page_limit_reached"])
    def test_header(self):
        self.assertEqual(original_fit(payload())[8:12], b".FIT")

    def test_crc_known_vector(self):
        self.assertEqual(fit_crc(b"123456789"), 0xBB3D)

    def test_corruption_rejected_even_with_valid_zip_crc(self):
        data = bytearray(original_fit(payload()))
        data[12] ^= 1
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("activity.fit", data)
        with self.assertRaisesRegex(ValueError, "file CRC"):
            original_fit(buf.getvalue())
