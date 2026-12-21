import tempfile
import unittest
from pathlib import Path
from cloud_bootstrap import bootstrap

class BootstrapTests(unittest.TestCase):
    def test_noninteractive_refused(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError):
                bootstrap(None, Path(d)/"tokens", terminal=False, read_email=None, read_secret=None)
    def test_private_bootstrap_and_no_overwrite(self):
        class Client:
            def __init__(self, **kwargs):
                assert kwargs["prompt_mfa"]() == "synthetic"
            def login(self, root):
                (Path(root)/"garmin_tokens.json").write_text("{}")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"tokens"
            args = dict(terminal=True, read_email=lambda _: "synthetic", read_secret=lambda _: "synthetic")
            bootstrap(Client, path, **args)
            self.assertEqual((path/"garmin_tokens.json").stat().st_mode & 0o777, 0o600)
            with self.assertRaises(RuntimeError):
                bootstrap(Client, path, **args)
