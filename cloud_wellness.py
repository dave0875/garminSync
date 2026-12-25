"""Read-only, offline-testable wellness adapter and immutable JSON staging.

The caller owns account binding, authentication and scheduling. This module
does not import an optional network dependency or perform I/O on import.
"""
import datetime as dt
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

# Method signatures checked against release 0.3.22, commit 453af062.
# A daily request is used even for range-capable endpoints to preserve date
# provenance. "training" retains its original key for compatibility.
_METHODS = {
    "sleep": "get_sleep_data",
    "hrv": "get_hrv_data",
    "resting_hr": "get_rhr_day",
    "stress": "get_stress_data",
    "body_battery": "get_body_battery",
    "training": "get_training_status",
    "training_readiness": "get_training_readiness",
    "training_load": "get_daily_training_status",
    "vo2max": "get_max_metrics",
}
METRICS = tuple(_METHODS)
MAX_JSON_BYTES = 32 * 1024 * 1024
MAX_STAGING_ENTRIES = 100_000
# Also recognize the eight-character private tempfile suffix used by the
# preceding draft candidate. Only owner-private reserved files are recovered.
_PENDING = re.compile(r"\.pending-(?:[0-9a-f]{32}|[a-z0-9_]{8})")
_ARTIFACT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z][a-z0-9_]{0,63}-[0-9a-f]{64}\.json")


class WellnessAcquisitionStopped(RuntimeError):
    """A caller-classified fatal upstream error stopped further requests."""


def wellness_fetchers(client):
    """Build date-only retrieval adapters from the authenticated client.

    Missing methods are omitted (reported as unsupported by acquire_wellness).
    No endpoint is invoked here. Preserve the returned object without applying
    clinical interpretations, calculating scores, or guessing missing values.
    """
    result = {}
    for metric, name in _METHODS.items():
        method = getattr(client, name, None)
        if callable(method):
            if metric == "body_battery":
                result[metric] = lambda day, method=method: method(day, day)
            else:
                result[metric] = method
    return result


def _private_root(destination):
    root = Path(destination).absolute()
    # Existing symlinks must not redirect staging into a different directory.
    if any(path.is_symlink() for path in (root, *root.parents)):
        raise ValueError("wellness staging path contains a symlink")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077):
        raise ValueError("wellness staging directory must be private and owned")
    for parent in root.parents:
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid())
                or (info.st_mode & 0o022 and not
                    (info.st_uid == 0 and info.st_mode & stat.S_ISVTX))):
            raise PermissionError("untrusted wellness staging ancestor")
    return root


@contextmanager
def _staging_lock(root):
    """Serialize wellness writers on a private local Linux directory inode."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("invalid wellness staging directory")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _private_pending(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and info.st_mode & 0o077 == 0 and info.st_nlink in (1, 2))


def _recover_pending(dirfd):
    """Remove abandoned reserved names; never remove the canonical artifact.

    A crash between link and unlink leaves an inode with two links. Only
    unlink a recognized private pending name when its other link is the
    matching canonical artifact inside this directory. An unexpected link,
    symlink, unsafe ownership, or permission anomaly fails closed.
    """
    pending, canonical = [], {}
    with os.scandir(dirfd) as entries:
        for index, entry in enumerate(entries, 1):
            if index > MAX_STAGING_ENTRIES:
                raise ValueError("wellness staging entry limit exceeded")
            if _PENDING.fullmatch(entry.name):
                info = entry.stat(follow_symlinks=False)
                if not _private_pending(info):
                    raise ValueError("invalid pending wellness artifact")
                pending.append((entry.name, info))
            elif _ARTIFACT.fullmatch(entry.name):
                info = entry.stat(follow_symlinks=False)
                canonical.setdefault((info.st_dev, info.st_ino), []).append(info)
    # Validate every pending name before mutating anything. Unexpected
    # hardlinks must be resolved explicitly by a private local operator.
    for _, info in pending:
        if info.st_nlink == 2:
            others = canonical.get((info.st_dev, info.st_ino), [])
            if len(others) != 1 or not _private_pending(others[0]) or others[0].st_nlink != 2:
                raise ValueError("unrecognized pending wellness link")
    for name, _ in pending:
        os.unlink(name, dir_fd=dirfd)
    if pending:
        os.fsync(dirfd)


def _store(root, target, data):
    name = root / f".pending-{uuid.uuid4().hex}"
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(name, target)
            dirfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
            return "written"
        except FileExistsError:
            # Existing artifacts are untrusted until content and permissions
            # have been verified. Do not follow links or replace any artifact.
            existing = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(existing, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1
                        or info.st_size != len(data)
                        or stream.read(len(data) + 1) != data):
                    raise ValueError("artifact mismatch")
            return "unchanged"
    finally:
        os.unlink(name)
        dirfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)


def acquire_wellness(fetchers, destination, start, end, *, fatal_errors=(),
                     unavailable_errors=()):
    """Fetch metrics independently; preserve raw JSON revisions.

    Caller uses its configured account timezone to choose explicit dates.
    None and empty containers denote unavailable; false and zero are retained.
    "written"/"unchanged" attest JSON ingestion, not physiological availability.
    Caller can supply fatal exception classes (auth, throttling, transport)
    and endpoint absence classes. Fatal events stop requests immediately and
    raise only a sanitized exception; successfully staged data remains local.
    """
    if type(start) is not dt.date or type(end) is not dt.date:
        raise ValueError("expected dates")
    days = (end - start).days + 1
    if not 1 <= days <= 31:
        raise ValueError("date range must contain 1–31 days")
    root = _private_root(destination)
    with _staging_lock(root) as dirfd:
        _recover_pending(dirfd)
        return _acquire(fetchers, root, start, days, fatal_errors, unavailable_errors)


def _acquire(fetchers, root, start, days, fatal_errors, unavailable_errors):
    results = []
    for offset in range(days):
        day = (start + dt.timedelta(days=offset)).isoformat()
        for metric in METRICS:
            status = "unsupported"
            if metric in fetchers:
                try:
                    value = fetchers[metric](day)
                except unavailable_errors:
                    # Specific absence (404) may subclass a transport error.
                    status = "unavailable"
                except fatal_errors:
                    raise WellnessAcquisitionStopped("wellness acquisition stopped") from None
                except Exception:
                    # Never expose upstream exception strings containing private data.
                    status = "error"
                else:
                    if value is None or (isinstance(value, (dict, list)) and not value):
                        status = "unavailable"
                    else:
                        try:
                            data = json.dumps(
                                {"date": day, "metric": metric, "source": "cloud",
                                 "payload": value},
                                sort_keys=True, allow_nan=False,
                            ).encode()
                            if len(data) > MAX_JSON_BYTES:
                                raise ValueError("wellness payload too large")
                            digest = hashlib.sha256(data).hexdigest()
                            target = root / f"{day}-{metric}-{digest}.json"
                            status = _store(root, target, data)
                        except Exception:
                            # Storage failure cannot be counted as successful acquisition.
                            status = "error"
            results.append({"date": day, "metric": metric, "status": status})
    return results
