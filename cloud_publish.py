"""Opt-in immutable publication to a separately enrolled Drive folder.

No network calls on import. Never uses the native USB backup remote or defaults.
"""
from __future__ import annotations

import configparser
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
from dataclasses import dataclass

REMOTE = "garmin-wireless"
MARKER = "_garmin_wireless_target_v1"
MAX_BYTES = 64 * 1024 * 1024
MAX_FILES = 10000
SHA = re.compile(r"[a-f0-9]{64}")
ACTIVITY = re.compile(r"[1-9][0-9]*-([a-f0-9]{64})\.fit")
WELLNESS = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})-[a-z][a-z0-9_]{0,63}-([a-f0-9]{64})\.json")
FOLDER_ID = re.compile(r"[a-zA-Z0-9_-]{10,128}")
ALLOWED_DRIVE_KEYS = {
    "type", "root_folder_id", "token", "scope", "client_id", "client_secret", "team_drive"
}


class PublishError(RuntimeError):
    """Fixed, non-sensitive failure messages only."""


@dataclass(frozen=True)
class PublishConfig:
    config_path: Path
    folder_id: str
    marker_sha256: str


def _private_dir(path):
    path = Path(path)
    if not path.is_absolute() or any(part == ".." for part in path.parts):
        raise PublishError("absolute private directory required")
    # The final directory must be private. Refuse symlink ancestors, even if
    # the resolved final directory would otherwise satisfy owner-only checks.
    try:
        for parent in (path, *path.parents):
            s = parent.lstat()
            if (not stat.S_ISDIR(s.st_mode) or s.st_uid not in (0, os.getuid())
                    or (s.st_mode & 0o022 and not s.st_mode & stat.S_ISVTX)):
                raise PublishError("invalid or untrusted directory path")
        s = path.lstat()
        if s.st_uid != os.getuid() or s.st_mode & 0o077:
            raise PublishError("directory is not private")
    except OSError:
        raise PublishError("private directory unavailable") from None
    return path


def _read_private(path, limit):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            s = os.fstat(stream.fileno())
            if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid()
                    or s.st_mode & 0o077 or s.st_nlink != 1 or s.st_size > limit):
                raise PublishError("invalid private file")
            data = stream.read(limit + 1)
            if len(data) > limit or len(data) != s.st_size:
                raise PublishError("private file changed or exceeded bound")
            return data
    except OSError:
        raise PublishError("private file unavailable") from None


def _admit(config):
    if not isinstance(config, PublishConfig):
        raise PublishError("explicit publication configuration required")
    path = Path(config.config_path)
    _private_dir(path.parent)
    if not isinstance(config.folder_id, str) or not FOLDER_ID.fullmatch(config.folder_id):
        raise PublishError("explicit Drive folder ID required")
    if not isinstance(config.marker_sha256, str) or not SHA.fullmatch(config.marker_sha256):
        raise PublishError("explicit Drive folder proof required")
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(_read_private(path, 1024 * 1024).decode("utf-8"))
        if parser.defaults() or parser.sections() != [REMOTE]:
            raise PublishError("dedicated configuration must contain exactly one cloud remote")
        values = dict(parser[REMOTE])
        if (set(values) - ALLOWED_DRIVE_KEYS
                or values.get("type") != "drive"
                or values.get("root_folder_id") != config.folder_id
                or values.get("scope") not in ("drive", "drive.file")
                or not values.get("token")
                or not values.get("client_id")
                or values.get("team_drive")):
            raise PublishError("Drive remote is not enrolled")
    except (configparser.Error, UnicodeError):
        raise PublishError("invalid dedicated configuration") from None
    return path


def _rclone(args, *, timeout):
    # No shell; no inherited RCLONE_* variables, debug settings, or tokens.
    env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    try:
        result = subprocess.run(args, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise PublishError("Drive command failed or timed out") from None
    if result.returncode:
        raise PublishError("Drive command failed")
    return result.stdout


def _invoke(config, runner, command, *args):
    path = _admit(config)  # Token refresh may rewrite config; recheck each call.
    argv = ["/usr/bin/rclone", "--config", str(path),
            "--drive-skip-shortcuts", "--retries", "1", "--low-level-retries", "2",
            "--contimeout", "15s", "--timeout", "30s",
            "--tpslimit", "2", "--tpslimit-burst", "2", command, *args]
    try:
        return runner(argv, timeout=120)
    except Exception:
        # A runner/library exception can contain paths or credentials.
        raise PublishError("Drive command failed") from None


def _remote_name(kind, filename):
    pattern = ACTIVITY if kind == "activity" else WELLNESS
    match = pattern.fullmatch(filename)
    if not match:
        raise PublishError("unexpected staged artifact filename")
    if kind == "wellness":
        try:
            dt.date.fromisoformat(match.group(1))
        except ValueError:
            raise PublishError("invalid wellness filename date") from None
    return kind + "-" + filename, match.group(match.lastindex)


def _inventory(activities, wellness, validate_fit):
    artifacts = {}
    for kind, directory in (("activity", activities), ("wellness", wellness)):
        if directory is None:
            continue
        root = _private_dir(directory)
        try:
            files = sorted(root.iterdir())
        except OSError:
            raise PublishError("staging directory unavailable") from None
        for source in files:
            if source.name.startswith("."):
                continue  # local state is never transferred
            name, digest = _remote_name(kind, source.name)
            data = _read_private(source, MAX_BYTES)
            if hashlib.sha256(data).hexdigest() != digest:
                raise PublishError("staged artifact hash mismatch")
            if kind == "activity" and validate_fit is not None:
                try:
                    if validate_fit(data) is False:
                        raise ValueError
                except Exception:
                    raise PublishError("staged FIT semantic validation failed") from None
            if len(artifacts) >= MAX_FILES:
                raise PublishError("staging object limit exceeded")
            artifacts[name] = (source, digest, len(data), hashlib.md5(data, usedforsecurity=False).hexdigest())
    return artifacts


def _listing(config, runner):
    raw = _invoke(config, runner, "lsjson", REMOTE + ":", "--hash", "--max-depth", "1")
    # One isolated, flat directory. Never follow a native backup folder.
    try:
        entries = json.loads(raw)
        if not isinstance(entries, list) or len(entries) > MAX_FILES + 1:
            raise TypeError
        files = {}
        for item in entries:
            name = item["Name"]
            if not isinstance(name, str) or item["IsDir"] is not False or name in files:
                raise PublishError("ambiguous or unexpected Drive object")
            if item["Path"] != name or type(item["Size"]) is not int or item["Size"] < 0:
                raise PublishError("ambiguous or unexpected Drive object")
            if name != MARKER:
                if name.startswith("activity-"):
                    _remote_name("activity", name[len("activity-"):])
                elif name.startswith("wellness-"):
                    _remote_name("wellness", name[len("wellness-"):])
                else:
                    raise PublishError("non-wireless object in approved folder")
            files[name] = item
        return files
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise PublishError("invalid Drive listing") from None


def _download_hash(config, runner, name):
    raw = _invoke(config, runner, "hashsum", "SHA256", REMOTE + ":" + name, "--download")
    try:
        text = raw.decode("ascii").strip()
        # A single exact hash line is required, not a blank/unsupported result.
        match = re.fullmatch(r"([0-9a-fA-F]{64})[ \t]+" + re.escape(name), text)
        if match is None:
            raise ValueError
        return match.group(1).lower()
    except (UnicodeError, ValueError):
        raise PublishError("Drive readback did not produce one SHA-256") from None


def _verify_marker(config, runner, listing):
    item = listing.get(MARKER)
    if item is None or item["Size"] != 32:
        raise PublishError("approved folder proof missing")
    if _download_hash(config, runner, MARKER) != config.marker_sha256:
        raise PublishError("approved folder proof mismatch")


def _verify_metadata(item, digest, size, md5):
    if item["Size"] != size:
        raise PublishError("existing Drive object conflicts with staging")
    hashes = item.get("Hashes") or {}
    if not isinstance(hashes, dict):
        raise PublishError("invalid Drive hash listing")
    normalized = {k.lower().replace("-", ""): v.lower() for k, v in hashes.items()
                  if isinstance(k, str) and isinstance(v, str)}
    found = False
    for key, expected in (("sha256", digest), ("md5", md5)):
        value = normalized.get(key)
        if value:
            if value != expected:
                raise PublishError("existing Drive object conflicts with staging")
            found = True
    return found


def _receipt(path, config):
    """Private receipt of earlier actual SHA readbacks; never a remote listing."""
    if not path.exists() and not path.is_symlink():
        return {}
    try:
        value = json.loads(_read_private(path, 5 * 1024 * 1024))
        if (value["folder_id"] != config.folder_id
                or value["marker_sha256"] != config.marker_sha256
                or not isinstance(value["verified"], dict)):
            raise ValueError
        return value["verified"]
    except (ValueError, TypeError, KeyError, UnicodeError):
        raise PublishError("invalid or mismatched publication receipt") from None


def _save_receipt(path, config, receipt):
    payload = json.dumps({"folder_id": config.folder_id, "marker_sha256": config.marker_sha256,
                          "verified": receipt}, sort_keys=True).encode()
    fd, name = tempfile.mkstemp(prefix=".receipt-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _lock(config):
    """Caller owns and automatically closes the descriptor after publication."""
    lock_path = Path(config.config_path).parent / ".publish.lock"
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            s = os.fstat(fd)
            if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid()
                    or s.st_mode & 0o077 or s.st_nlink != 1):
                raise PublishError("invalid publication lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
    except OSError:
        raise PublishError("publication already running or lock unavailable") from None


def publish(config, activities, wellness, *, runner=_rclone, max_uploads=10, validate_fit=None):
    """Publish known content-addressed files and verify by remote SHA-256.

    max_uploads bounds new or previously-unverified readbacks per invocation.
    verified counts actual readbacks performed now; matched counts prior actual
    readbacks whose hashes and sizes still match remote metadata. pending counts
    staged artifacts not yet positively verified. Never claim freshness if
    pending is nonzero. A receipt cannot prove remote bytes have not changed
    since a previous readback; full periodic parity remains a separate gate.
    Optional validate_fit receives the original FIT bytes before mutation.
    """
    try:
        if type(max_uploads) is not int or not 1 <= max_uploads <= 100:
            raise PublishError("invalid publication batch size")
        return _publish(config, activities, wellness, runner, max_uploads, validate_fit)
    except OSError:
        raise PublishError("local publication I/O failed") from None


def _publish(config, activities, wellness, runner, limit, validate_fit):
    path = _admit(config)
    with _lock(config):
        artifacts = _inventory(activities, wellness, validate_fit)
        receipt_path = path.parent / ".publication-receipt.json"
        receipt = _receipt(receipt_path, config)
        listing = _listing(config, runner)
        _verify_marker(config, runner, listing)
        missing, unverified = [], []
        matched = 0
        historical_names = set()
        for name, (source, digest, size, md5) in artifacts.items():
            if name not in listing:
                missing.append(name)
                receipt.pop(name, None)
            elif (_verify_metadata(listing[name], digest, size, md5)
                  and receipt.get(name) == [digest, size]):
                matched += 1
                historical_names.add(name)
            else:
                unverified.append(name)
        # Existing, unverified artifacts receive actual readback before any new
        # write. A bounded readback batch can safely make progress on reruns.
        verified = uploaded = 0
        for name in unverified[:limit]:
            _, digest, size, md5 = artifacts[name]
            if _download_hash(config, runner, name) != digest:
                raise PublishError("Drive readback mismatch")
            receipt[name] = [digest, size]
            _save_receipt(receipt_path, config, receipt)
            verified += 1
        if len(unverified) <= limit:
            with tempfile.TemporaryDirectory(prefix=".upload-", dir=path.parent) as temporary:
                for name in missing[:limit - verified]:
                    source, digest, size, md5 = artifacts[name]
                    data = _read_private(source, MAX_BYTES)
                    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                        raise PublishError("staged artifact changed")
                    snapshot = Path(temporary) / name
                    fd = os.open(snapshot, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(data)
                        stream.flush()
                        os.fsync(stream.fileno())
                    # Recheck the pinned marker immediately before each write.
                    _verify_marker(config, runner, listing)
                    _invoke(config, runner, "copyto", str(snapshot), REMOTE + ":" + name,
                            "--immutable", "--checksum")
                    if _download_hash(config, runner, name) != digest:
                        raise PublishError("Drive readback mismatch")
                    receipt[name] = [digest, size]
                    _save_receipt(receipt_path, config, receipt)
                    verified += 1
                    uploaded += 1
                    snapshot.unlink()
        # Re-list and check current integrity for all actually verified and
        # receipt-matched artifacts. Pending objects are not counted as done.
        final = _listing(config, runner)
        _verify_marker(config, runner, final)
        for name, (_, digest, size, md5) in artifacts.items():
            if receipt.get(name) != [digest, size]:
                continue
            if name not in final:
                raise PublishError("Drive object missing after publication")
            current_hash = _verify_metadata(final[name], digest, size, md5)
            if name in historical_names and not current_hash:
                raise PublishError("previously verified object lacks current hash metadata")
        return {"verified": verified, "uploaded": uploaded, "matched": matched,
                "pending": len(artifacts) - verified - matched}
