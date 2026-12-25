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
        token_dir = Path.home() / ".local/state/garmin-wireless/tokens"
        with patch("cloud_bootstrap.sys.stdin.isatty", return_value=True), \
                patch("cloud_bootstrap.sys.stderr.isatty", return_value=True), \
                patch("cloud_bootstrap.runtime_admission") as admit, \
                patch("cloud_bootstrap.enroll_interactive") as enroll:
            self.assertEqual(main([str(token_dir), "--reauthenticate"]), 0)
            admit.assert_called_once()
            enroll.assert_called_once_with(token_dir, reauthenticate=True)

    def test_stale_runtime_admission_blocks_enrollment(self):
        with patch("cloud_bootstrap.sys.stdin.isatty", return_value=True), \
                patch("cloud_bootstrap.sys.stderr.isatty", return_value=True), \
                patch("cloud_bootstrap.runtime_admission", side_effect=PermissionError), \
                patch("cloud_bootstrap.enroll_interactive") as enroll:
            self.assertEqual(main([str(Path.home() / ".local/state/garmin-wireless/tokens")]), 1)
            enroll.assert_not_called()

    def test_ci_refused_even_with_tty(self):
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
                patch("cloud_bootstrap.sys.stdin.isatty", return_value=True), \
                patch("cloud_bootstrap.sys.stderr.isatty", return_value=True), \
                patch("cloud_bootstrap.enroll_interactive") as enroll:
            self.assertEqual(main(["/private/tokens"]), 2)
            enroll.assert_not_called()
