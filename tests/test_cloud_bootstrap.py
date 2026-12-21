import unittest
import os
from pathlib import Path
from unittest.mock import patch
from cloud_bootstrap import main


class BootstrapTests(unittest.TestCase):
    def test_noninteractive_refused(self):
        with patch("cloud_bootstrap.sys.stdin.isatty", return_value=False), \
                patch("cloud_bootstrap.enroll_interactive") as enroll:
            self.assertEqual(main(["/private/tokens"]), 2)
            enroll.assert_not_called()

    def test_uses_only_bound_enrollment_path(self):
        with patch("cloud_bootstrap.sys.stdin.isatty", return_value=True), \
                patch("cloud_bootstrap.sys.stderr.isatty", return_value=True), \
                patch("cloud_bootstrap.enroll_interactive") as enroll:
            self.assertEqual(main(["/private/tokens", "--reauthenticate"]), 0)
            enroll.assert_called_once_with(Path("/private/tokens"), reauthenticate=True)

    def test_ci_refused_even_with_tty(self):
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
                patch("cloud_bootstrap.sys.stdin.isatty", return_value=True), \
                patch("cloud_bootstrap.sys.stderr.isatty", return_value=True), \
                patch("cloud_bootstrap.enroll_interactive") as enroll:
            self.assertEqual(main(["/private/tokens"]), 2)
            enroll.assert_not_called()
