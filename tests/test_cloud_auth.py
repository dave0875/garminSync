import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cloud_auth import (AccountMismatch, AuthenticationError, RateLimited, TOKEN, BINDING,
                        authenticated_client, enroll_interactive, private_store, _identity)


def tokens(value="synthetic"):
    return json.dumps({"di_token": value, "di_refresh_token": "fixture", "di_client_id": "fixture"}).encode()


class Client:
    profile_id = 42

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def login(self, path):
        self.path = Path(path)
        if self.kwargs["password"]:
            self.kwargs["prompt_mfa"]()
        token = self.path / TOKEN
        token.write_bytes(tokens("new"))
        token.chmod(0o600)
        return None, None


def setup_store(root):
    p = private_store(Path(root) / "tokens", existing=False)
    for name, data in [(TOKEN, tokens()), (BINDING, json.dumps(
            {"schema": 1, "profile_sha256": _identity(Client())}).encode())]:
        file = p / name
        file.write_bytes(data)
        file.chmod(0o600)
    return p


class AuthTests(unittest.TestCase):
    def test_resume_and_permissions(self):
        with tempfile.TemporaryDirectory() as d:
            p = setup_store(d)
            with authenticated_client(p, factory=Client) as c:
                self.assertIsNone(c.kwargs["email"])
                self.assertIsNone(c.kwargs["password"])
                self.assertNotEqual(c.path, p)
                with self.assertRaises(AuthenticationError):
                    c.kwargs["prompt_mfa"]()
                self.assertEqual((p / TOKEN).read_bytes(), tokens())
            self.assertEqual((p / TOKEN).read_bytes(), tokens("new"))
            (p / TOKEN).chmod(0o644)
            with self.assertRaises(PermissionError):
                with authenticated_client(p, factory=Client):
                    self.fail("client authorized")

    def test_missing_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            p = private_store(Path(d) / "tokens", existing=False)
            with self.assertRaises(FileNotFoundError):
                with authenticated_client(p, factory=lambda **kw: self.fail("client constructed")):
                    self.fail("unexpected session")
            (p / TOKEN).symlink_to("/dev/null")
            with self.assertRaises(PermissionError):
                private_store(p)

    def test_hardlinked_token_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = setup_store(d)
            os.link(p / TOKEN, p / "copy")
            with self.assertRaises(PermissionError):
                private_store(p)

    def test_untrusted_parent_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            p = setup_store(d)
            alias = Path(d) / "alias"
            alias.symlink_to(p, target_is_directory=True)
            with self.assertRaises(PermissionError):
                private_store(alias)
            Path(d).chmod(0o777)
            try:
                with self.assertRaises(PermissionError):
                    private_store(p)
            finally:
                Path(d).chmod(0o700)

    def test_wrong_account_and_no_token_replacement(self):
        class Other(Client):
            profile_id = 43
        with tempfile.TemporaryDirectory() as d:
            p = setup_store(d)
            with self.assertRaises(AccountMismatch):
                with authenticated_client(p, factory=Other):
                    self.fail("wrong account admitted")
            self.assertEqual((p / TOKEN).read_bytes(), tokens())

    def test_exclusive_lock(self):
        with tempfile.TemporaryDirectory() as d:
            p = setup_store(d)
            with authenticated_client(p, factory=Client):
                with self.assertRaises(BlockingIOError):
                    with authenticated_client(p, factory=Client):
                        self.fail("concurrent session admitted")

    def test_refresh_preserved_on_fetch_failure(self):
        with tempfile.TemporaryDirectory() as d:
            p = setup_store(d)
            with self.assertRaisesRegex(RuntimeError, "synthetic fetch"):
                with authenticated_client(p, factory=Client):
                    raise RuntimeError("synthetic fetch")
            self.assertEqual((p / TOKEN).read_bytes(), tokens("new"))

    def test_rate_limit_sanitized(self):
        class GarminConnectTooManyRequestsError(Exception):
            pass
        class Limited(Client):
            def login(self, path):
                raise GarminConnectTooManyRequestsError("private detail")
        with tempfile.TemporaryDirectory() as d:
            p = setup_store(d)
            with self.assertRaisesRegex(RateLimited, "^Garmin rate limit; wait before next attempt$"):
                with authenticated_client(p, factory=Limited):
                    self.fail("session admitted")

    def test_enrollment_requires_tty(self):
        with tempfile.TemporaryDirectory() as d, patch("sys.stdin.isatty", return_value=False):
            p = Path(d) / "tokens"
            with self.assertRaises(AuthenticationError):
                enroll_interactive(p, factory=Client)
            self.assertFalse(p.exists())

    def test_enrollment_then_resume_and_wrong_reauth(self):
        with tempfile.TemporaryDirectory() as d, patch("sys.stdin.isatty", return_value=True), \
                patch("sys.stderr.isatty", return_value=True), \
                patch("builtins.input", side_effect=["fixture", "YES"]), \
                patch("cloud_auth._hidden", side_effect=["password", "otp"]):
            p = Path(d) / "tokens"
            enroll_interactive(p, factory=Client)
            self.assertTrue((p / BINDING).exists())
            with authenticated_client(p, factory=Client):
                pass
            with self.assertRaises(AuthenticationError):
                enroll_interactive(p, factory=Client)

    def test_cancel_leaves_no_tokens_or_binding(self):
        with tempfile.TemporaryDirectory() as d, patch("sys.stdin.isatty", return_value=True), \
                patch("sys.stderr.isatty", return_value=True), \
                patch("builtins.input", side_effect=["fixture", "NO"]), \
                patch("cloud_auth._hidden", side_effect=["password", "otp"]):
            p = Path(d) / "tokens"
            with self.assertRaises(AuthenticationError):
                enroll_interactive(p, factory=Client)
            self.assertFalse((p / TOKEN).exists())
            self.assertFalse((p / BINDING).exists())

    def test_reauth_wrong_account_preserves_binding_and_tokens(self):
        class Other(Client):
            profile_id = 43
        with tempfile.TemporaryDirectory() as d, patch("sys.stdin.isatty", return_value=True), \
                patch("sys.stderr.isatty", return_value=True), \
                patch("builtins.input", return_value="fixture"), \
                patch("cloud_auth._hidden", side_effect=["password", "otp"]):
            p = setup_store(d)
            expected = (p / BINDING).read_bytes()
            with self.assertRaises(AccountMismatch):
                enroll_interactive(p, reauthenticate=True, factory=Other)
            self.assertEqual((p / BINDING).read_bytes(), expected)
            self.assertEqual((p / TOKEN).read_bytes(), tokens())

    def test_reauth_same_account(self):
        with tempfile.TemporaryDirectory() as d, patch("sys.stdin.isatty", return_value=True), \
                patch("sys.stderr.isatty", return_value=True), \
                patch("builtins.input", side_effect=["fixture", "YES"]), \
                patch("cloud_auth._hidden", side_effect=["password", "otp"]):
            p = setup_store(d)
            expected = (p / BINDING).read_bytes()
            enroll_interactive(p, reauthenticate=True, factory=Client)
            self.assertEqual((p / BINDING).read_bytes(), expected)
            self.assertEqual((p / TOKEN).read_bytes(), tokens("new"))

    def test_unbound_token_refused_before_login(self):
        with tempfile.TemporaryDirectory() as d:
            p = setup_store(d)
            (p / BINDING).unlink()
            with self.assertRaises(FileNotFoundError):
                with authenticated_client(p, factory=lambda **kw: self.fail("client constructed")):
                    self.fail("unbound session admitted")

    def test_missing_stable_identity(self):
        class NoIdentity(Client):
            profile_id = None
        with tempfile.TemporaryDirectory() as d:
            p = setup_store(d)
            with self.assertRaises(AuthenticationError):
                with authenticated_client(p, factory=NoIdentity):
                    self.fail("unidentified account admitted")
            self.assertEqual((p / TOKEN).read_bytes(), tokens())
