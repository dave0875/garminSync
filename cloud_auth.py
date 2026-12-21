"""Linux/POSIX-only private authentication for the optional Connect adapter.

The caller must keep the returned context open while using the client; the
exclusive per-store lock covers token refreshes as well as login. No account
credentials are accepted from the environment, arguments, or service.
"""
from contextlib import contextmanager
import fcntl
from getpass import getpass
import hashlib
import hmac
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import stat
import sys
import tempfile
import warnings
from getpass import GetPassWarning

CLIENT_VERSION = "0.3.22"
TOKEN = "garmin_tokens.json"
BINDING = "account-binding.json"
LOCK = ".auth.lock"
MAX_SECRET_BYTES = 256 * 1024


class AuthenticationError(RuntimeError):
    """Credentials/tokens need explicit local operator attention."""


class RateLimited(RuntimeError):
    """Remote rate limitation; do not immediately retry or reauthenticate."""


class AuthConnectionError(RuntimeError):
    """Authentication service/network failure; no prompt or fallback."""


class AccountMismatch(AuthenticationError):
    """Authenticated server identity differs from the enrollment."""


def _valid_dir(path, *, private=False):
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode):
        raise PermissionError("invalid directory in token-store ancestry")
    if private:
        if s.st_uid != os.geteuid() or s.st_mode & 0o077:
            raise PermissionError("token directory must be owner-only")
    elif s.st_uid not in (0, os.geteuid()):
        raise PermissionError("untrusted token-store parent owner")
    elif s.st_mode & 0o022:
        # Root-owned sticky /tmp is safe for an owner-controlled child;
        # other users cannot rename the child. All descendants still checked.
        if not (s.st_uid == 0 and s.st_mode & stat.S_ISVTX):
            raise PermissionError("writable token-store parent")


def _valid_file(path):
    s = path.lstat()
    if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid()
            or s.st_mode & 0o077 or s.st_nlink != 1):
        raise PermissionError("secret file must be private and unlinked")
    return s


def _present(path):
    return path.exists() or path.is_symlink()


def private_store(path, *, existing=True):
    root = Path(path).expanduser()
    if not root.is_absolute() or ".." in root.parts or root == Path(root.anchor):
        raise ValueError("dedicated absolute token directory required")
    # Walk root-down without resolving symlinks. A hostile group/world writable
    # directory can replace even an otherwise private descendant.
    for parent in reversed(root.parents):
        if not existing and not _present(parent):
            parent.mkdir(mode=0o700)
        _valid_dir(parent)
    if not existing:
        root.mkdir(mode=0o700, exist_ok=True)
    _valid_dir(root, private=True)
    for name in (TOKEN, BINDING, LOCK):
        path = root / name
        if _present(path) or (existing and name in (TOKEN, BINDING)):
            _valid_file(path)
    return root


def _read_private(path):
    _valid_file(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
        s = os.fstat(f.fileno())
        if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid()
                or s.st_mode & 0o077 or s.st_nlink != 1):
            raise PermissionError("invalid secret file")
        data = f.read(MAX_SECRET_BYTES + 1)
    if not data or len(data) > MAX_SECRET_BYTES:
        raise AuthenticationError("private state file has invalid length")
    return data


def _atomic_private(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if _present(path):
            _valid_file(path)
        os.replace(tmp, path)
        dirfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextmanager
def _lock(root):
    fd = os.open(root / LOCK,
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        s = os.fstat(fd)
        if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid()
                or s.st_mode & 0o077 or s.st_nlink != 1):
            raise PermissionError("invalid authentication lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


@contextmanager
def _quiet_library():
    # This optional CLI runs standalone. The client may emit raw identifiers
    # or response messages at some log levels; do not forward them to journald.
    names = ("garminconnect", "urllib3", "requests", "curl_cffi")
    affected = {name for name in logging.Logger.manager.loggerDict
                if any(name == prefix or name.startswith(prefix + ".") for prefix in names)}
    affected.update(names)
    previous = {}
    for name in affected:
        logger = logging.getLogger(name)
        previous[name] = logger.level
        logger.setLevel(logging.CRITICAL + 1)
    try:
        yield
    finally:
        for name, level in previous.items():
            logging.getLogger(name).setLevel(level)


def _library_factory(**kwargs):
    try:
        if importlib.metadata.version("garminconnect") != CLIENT_VERSION:
            raise AuthenticationError("optional client version is not qualified")
        # Lazy import: native USB code never loads this module or dependency.
        from garminconnect import Garmin
    except ImportError:
        raise AuthenticationError("optional client is not installed") from None
    return Garmin(**kwargs, retry_attempts=0, verify_login=True)


def _deny_mfa():
    raise AuthenticationError("MFA requires explicit local enrollment")


def _login(factory, candidate, **kwargs):
    try:
        client = factory(**kwargs)
        outcome = client.login(str(candidate))
        if outcome != (None, None):
            raise AuthenticationError("login did not complete")
        return client
    except AuthenticationError:
        raise
    except Exception as exc:
        if type(exc).__name__ == "GarminConnectTooManyRequestsError":
            raise RateLimited("Garmin rate limit; wait before next attempt") from None
        if type(exc).__name__ == "GarminConnectAuthenticationError":
            raise AuthenticationError("authentication rejected; local re-enrollment required") from None
        raise AuthConnectionError("Garmin login unavailable or invalid") from None


def _identity(client):
    # Exact pinned wheel sets this from authenticated socialProfile.profileId,
    # rather than from a self-described username or unverified token payload.
    value = getattr(client, "profile_id", None)
    if type(value) is not int or value <= 0:
        raise AuthenticationError("authenticated account lacks stable identity")
    return hashlib.sha256(f"garmin-profile-id-v1:{value}".encode()).hexdigest()


def _binding(root):
    try:
        obj = json.loads(_read_private(root / BINDING))
        digest = obj["profile_sha256"]
        if (obj["schema"] != 1 or not isinstance(digest, str) or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)):
            raise ValueError("invalid binding")
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise AuthenticationError("invalid account enrollment binding") from None
    return digest


def _require_identity(client, expected):
    if not hmac.compare_digest(_identity(client), expected):
        raise AccountMismatch("Garmin account does not match local enrollment")


def _token_bytes(path):
    data = _read_private(path)
    try:
        obj = json.loads(data)
        # Refuse stale legacy or empty caches. The exact pinned library persists
        # DI access and refresh tokens and a DI client identity.
        if not isinstance(obj, dict) or any(
                not isinstance(obj.get(k), str) or not obj[k]
                for k in ("di_token", "di_refresh_token", "di_client_id")):
            raise ValueError("incomplete cache")
    except (ValueError, UnicodeError):
        raise AuthenticationError("invalid or incomplete token cache") from None
    return data


@contextmanager
def authenticated_client(path, *, factory=None):
    """Resume only enrolled tokens; lock and candidate store span all calls.

    No persistent token change before authenticated identity verification.
    Never introduce a credential/interactive fallback. Session refreshes
    are committed atomically for the bound account even when a fetch fails.
    """
    root = private_store(path)
    factory = factory or _library_factory
    with _lock(root), _quiet_library():
        private_store(root)
        expected = _binding(root)
        with tempfile.TemporaryDirectory(prefix=".session-", dir=root) as work:
            candidate = Path(work)
            _atomic_private(candidate / TOKEN, _token_bytes(root / TOKEN))
            client = _login(factory, candidate, email=None, password=None,
                            prompt_mfa=_deny_mfa, return_on_mfa=False)
            _require_identity(client, expected)
            try:
                yield client
            finally:
                # Preserve refresh tokens in the event a data endpoint fails.
                # Never promote a session whose account changed.
                _require_identity(client, expected)
                _atomic_private(root / TOKEN, _token_bytes(candidate / TOKEN))


def _hidden(prompt):
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        return getpass(prompt)


def enroll_interactive(path, *, reauthenticate=False, factory=None):
    """Enroll via explicit local TTY credentials/MFA; reject implicit rebind."""
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise AuthenticationError("enrollment requires a private local TTY")
    root = private_store(path, existing=reauthenticate)
    factory = factory or _library_factory
    with _lock(root), _quiet_library():
        private_store(root, existing=reauthenticate)
        if reauthenticate:
            expected = _binding(root)
        else:
            if _present(root / TOKEN) or _present(root / BINDING):
                raise AuthenticationError("existing enrollment; use explicit reauthentication")
            expected = None
        email = input("Garmin email: ").strip()
        password = _hidden("Garmin password: ")
        if not email or not password:
            raise AuthenticationError("email and password required")
        with tempfile.TemporaryDirectory(prefix=".enroll-", dir=root) as work:
            candidate = Path(work)
            try:
                client = _login(factory, candidate, email=email, password=password,
                                prompt_mfa=lambda: _hidden("Garmin MFA code: ").strip(),
                                return_on_mfa=False)
            finally:
                password = None
            identity = _identity(client)
            if expected is not None:
                _require_identity(client, expected)
            if input("Bind this authenticated account to the local store? Type YES: ") != "YES":
                raise AuthenticationError("enrollment not approved")
            token = _token_bytes(candidate / TOKEN)
            # Binding comes first: a crash cannot leave usable unbound tokens.
            # If initial enrollment stops between writes, remove the incomplete
            # private directory manually and repeat; no silent account change.
            if expected is None:
                data = json.dumps({"schema": 1, "profile_sha256": identity}).encode()
                _atomic_private(root / BINDING, data)
            _atomic_private(root / TOKEN, token)
