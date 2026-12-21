import tempfile
import unittest
from pathlib import Path
from cloud_auth import private_store, resume

class AuthTests(unittest.TestCase):
    def test_resume_and_permissions(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "tokens"
            private_store(p, existing=False)
            f = p / "garmin_tokens.json"
            f.touch(mode=0o600)
            class Client:
                def login(self, path):
                    self.path = path
            self.assertEqual(resume(Client, p).path, str(p))
            f.chmod(0o644)
            with self.assertRaises(PermissionError):
                resume(Client, p)
    def test_missing_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "tokens"
            private_store(p, existing=False)
            with self.assertRaises(FileNotFoundError):
                resume(lambda: self.fail("client constructed"), p)
            f = p / "garmin_tokens.json"
            f.symlink_to("/dev/null")
            with self.assertRaises(PermissionError):
                private_store(p)
