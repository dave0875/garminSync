"""Optional cloud activity acquisition. No network or Drive writes on import.

Staging is local, owner-only and distinct from the native device backup.
The caller supplies an authenticated client and its original-export method.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import time
import uuid
import zipfile

MAX_BYTES = 64 * 1024 * 1024
MAX_ACTIVITY_ID = (1 << 63) - 1
MAX_STAGED_ENTRIES = 100_000
_ARTIFACT = re.compile(r"([1-9][0-9]{0,18})-([0-9a-f]{64})[.]fit")
_PART = re.compile(r"[.]cloud-activity-part-[0-9a-f]{32}")
_LOCK_NAME = ".cloud-activity.lock"
_RECONCILE_STATE = ".cloud-reconcile.json"
_MAX_RECONCILE_IDS = 100
_MAX_RECONCILE_STATE_BYTES = 32 * 1024


def fit_crc(data):
    """FIT CRC-16 (reflected polynomial 0xA001, initial zero)."""
    crc = 0
    # A byte-table implementation avoids eight Python iterations per byte.
    for byte in data:
        crc = (crc >> 8) ^ _CRC_TABLE[(crc ^ byte) & 0xFF]
    return crc


def _make_crc_table():
    table = []
    for i in range(256):
        crc = i
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
        table.append(crc)
    return tuple(table)


_CRC_TABLE = _make_crc_table()


def _check_fit(data):
    if len(data) < 14 or len(data) > MAX_BYTES:
        raise ValueError("invalid FIT length")
    if data[0] not in (12, 14) or data[8:12] != b".FIT":
        raise ValueError("invalid FIT header")
    size = int.from_bytes(data[4:8], "little")
    # This path deliberately accepts only a single complete FIT file.
    if not size or len(data) != data[0] + size + 2:
        raise ValueError("invalid FIT length")
    if data[0] == 14:
        header_crc = int.from_bytes(data[12:14], "little")
        if header_crc and fit_crc(data[:12]) != header_crc:
            raise ValueError("invalid FIT header CRC")
    if fit_crc(memoryview(data)[:-2]) != int.from_bytes(data[-2:], "little"):
        raise ValueError("invalid FIT file CRC")


def original_fit(payload):
    """Extract the single FIT member without using archive paths on disk."""
    if not isinstance(payload, bytes):
        raise ValueError("expected original archive bytes")
    if len(payload) > MAX_BYTES:
        raise ValueError("archive too large")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        files = [i for i in archive.infolist()
                 if not i.is_dir() and i.filename.lower().endswith(".fit")]
        if len(files) != 1 or not 0 < files[0].file_size <= MAX_BYTES:
            raise ValueError("expected one bounded FIT")
        with archive.open(files[0]) as stream:
            data = stream.read(MAX_BYTES + 1)
        if len(data) != files[0].file_size:
            raise ValueError("FIT archive member size mismatch")
    _check_fit(data)
    return data


def validate_activity_fit(data):
    """Require Garmin FIT SDK decode and activity type before live publication.

    The SDK import is lazy; offline tests may inject a validator instead.
    Never return or log decoder errors, which may contain private values.
    """
    from garmin_fit_sdk import Decoder, Stream

    _check_fit(data)
    try:
        stream = Stream.from_byte_array(bytearray(data))
        try:
            messages, errors = Decoder(stream).read()
        finally:
            stream.close()
    except Exception:
        raise ValueError("FIT SDK decode failed") from None
    if errors:
        raise ValueError("FIT SDK decode failed")
    ids = messages.get("file_id_mesgs", [])
    if len(ids) != 1 or ids[0].get("type") not in ("activity", 4):
        raise ValueError("FIT is not an activity")
    # file_id alone is a valid FIT container, not a recorded workout. The
    # activity message and session inventory must actually describe it.
    sessions = messages.get("session_mesgs", [])
    activities = messages.get("activity_mesgs", [])
    if (not sessions or len(activities) != 1
            or activities[0].get("timestamp") is None
            or activities[0].get("num_sessions") != len(sessions)):
        raise ValueError("FIT lacks coherent activity and session records")
    import math
    for session in sessions:
        if (session.get("start_time") is None or session.get("timestamp") is None
                or session.get("sport") is None
                or any(type(session.get(key)) not in (int, float)
                       or not math.isfinite(session[key]) or session[key] < 0
                       for key in ("total_timer_time", "total_elapsed_time"))):
            raise ValueError("FIT lacks usable recorded session fields")


def _trusted_dir(info, *, private=False):
    if not stat.S_ISDIR(info.st_mode):
        raise PermissionError("invalid staging directory type")
    uid = os.getuid()
    if private:
        if info.st_uid != uid or info.st_mode & 0o077:
            raise PermissionError("activity staging must be owner-only")
    elif (info.st_uid not in (0, uid)
          or (info.st_mode & 0o022 and not
              (info.st_uid == 0 and info.st_mode & stat.S_ISVTX))):
        raise PermissionError("untrusted staging ancestor")


@contextmanager
def _private_root(path):
    root = Path(path).expanduser()
    if not root.is_absolute() or ".." in root.parts or len(root.parts) < 2:
        raise ValueError("absolute staging directory required")
    # Open every component without following symbolic links; use dir_fd for
    # all child operations so a path rename cannot retarget an active run.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(root.anchor, flags)
    try:
        _trusted_dir(os.fstat(fd))
        for index, part in enumerate(root.parts[1:], 1):
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            _trusted_dir(os.fstat(fd), private=index == len(root.parts) - 1)
        yield fd
    finally:
        os.close(fd)


def _private_file(info, *, max_links=1):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink > max_links
            or info.st_nlink < 1):
        raise PermissionError("invalid activity staging file")


@contextmanager
def _staging_lock(root):
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    fd = os.open(_LOCK_NAME, flags, 0o600, dir_fd=root)
    try:
        _private_file(os.fstat(fd))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("activity acquisition already running") from None
        yield
    finally:
        os.close(fd)


def _read_artifact(root, name):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    fd = os.open(name, flags, dir_fd=root)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        _private_file(info)
        if info.st_size > MAX_BYTES:
            raise ValueError("staged FIT too large")
        data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES or len(data) != info.st_size:
            raise ValueError("staged FIT size mismatch")
        return data


def _index_artifacts(root):
    """Recover abandoned private temp names and index canonical artifacts."""
    by_id = {}
    cleaned = False
    with os.scandir(root) as entries:
        for index, entry in enumerate(entries, 1):
            if index > MAX_STAGED_ENTRIES:
                raise ValueError("activity staging entry limit exceeded")
            name = entry.name
            if _PART.fullmatch(name):
                # A crash after atomic link can leave a second name for the
                # published inode. Remove only our reserved private part names.
                _private_file(entry.stat(follow_symlinks=False), max_links=2)
                os.unlink(name, dir_fd=root)
                cleaned = True
                continue
            match = _ARTIFACT.fullmatch(name)
            if match:
                by_id.setdefault(int(match[1]), []).append(name)
    if cleaned:
        os.fsync(root)
    return by_id


def _verify_artifact(root, name, validate):
    data = _read_artifact(root, name)
    if hashlib.sha256(data).hexdigest() != _ARTIFACT.fullmatch(name)[2]:
        raise ValueError("existing artifact mismatch")
    _check_fit(data)
    if validate is not None:
        validate(data)


def _publish(root, aid, data):
    digest = hashlib.sha256(data).hexdigest()
    name = f"{aid}-{digest}.fit"
    try:
        existing = _read_artifact(root, name)
    except FileNotFoundError:
        pass
    else:
        if existing != data:
            raise ValueError("existing artifact mismatch")
        return False
    part = f".cloud-activity-part-{uuid.uuid4().hex}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(part, flags, 0o600, dir_fd=root)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # Hard-link, not rename/replace: a revision name can never be replaced.
        try:
            os.link(part, name, src_dir_fd=root, dst_dir_fd=root,
                    follow_symlinks=False)
            written = True
        except FileExistsError:
            if _read_artifact(root, name) != data:
                raise ValueError("existing artifact mismatch")
            written = False
    finally:
        os.unlink(part, dir_fd=root)
        os.fsync(root)
    return written


class ActivityRejected(ValueError):
    """An individual original is unavailable or structurally invalid, not a provider fault."""


def _activity_bytes(download, aid, validate, *, isolate, unavailable_errors):
    try:
        raw = download(aid)
    except unavailable_errors:
        if isolate:
            raise ActivityRejected("missing_original") from None
        raise
    # The original endpoint may directly return a FIT or a ZIP. A non-ZIP,
    # non-FIT reply may be an authentication/error document; treat as fatal.
    try:
        if isolate and isinstance(raw, bytes) and raw[8:12] == b".FIT":
            _check_fit(raw)
            data = raw
        else:
            data = original_fit(raw)
        if validate is not None:
            validate(data)
    except (ValueError, zipfile.BadZipFile):
        if isolate and isinstance(raw, bytes) and (
                raw.startswith(b"PK\x03\x04") or raw.startswith(b"PK\x05\x06") or raw[8:12] == b".FIT"):
            raise ActivityRejected("invalid_original") from None
        raise
    return data


def acquire(client, destination, download, *, page_size=20, max_pages=5,
            max_downloads=100, refresh_existing=True, validate=None,
            isolate_content_errors=False, unavailable_errors=()):
    """Fetch bounded original-export archives into immutable local staging.

    Frequent polls may set refresh_existing=False to skip verified known IDs;
    separate reconciliation must set True to discover revised original bytes.
    The returned limits indicate an incomplete scan, never a complete backup.
    Supply validate_activity_fit for real acquisition before Drive publication.
    Network errors propagate immediately: retry/backoff belongs in the scheduler.
    """
    if (type(page_size) is not int or not 1 <= page_size <= 100
            or type(max_pages) is not int or not 1 <= max_pages <= 100
            or type(max_downloads) is not int or not 1 <= max_downloads <= 1000
            or type(refresh_existing) is not bool):
        raise ValueError("invalid acquisition bounds")
    written = downloaded = skipped = rejected = attempted = 0
    reasons = {"missing_original": 0, "invalid_original": 0}
    seen = set()

    def result(*, page_limit=False, download_limit=False):
        return {"written": written, "downloaded": downloaded, "skipped": skipped,
                "page_limit_reached": page_limit,
                "download_limit_reached": download_limit, "rejected": rejected, "attempted": attempted,
                **{f"rejected_{k}": v for k, v in reasons.items()}}

    with _private_root(destination) as root, _staging_lock(root):
        by_id = _index_artifacts(root)
        for page in range(max_pages):
            activities = client.get_activities(page * page_size, page_size)
            if not isinstance(activities, list) or len(activities) > page_size:
                raise ValueError("invalid activity page")
            for activity in activities:
                aid = activity.get("activityId") if isinstance(activity, dict) else None
                if type(aid) is not int or not 1 <= aid <= MAX_ACTIVITY_ID:
                    raise ValueError("invalid activity ID")
                if aid in seen:
                    continue
                seen.add(aid)
                if not refresh_existing and aid in by_id:
                    for name in by_id[aid]:
                        _verify_artifact(root, name, validate)
                    skipped += 1
                    continue
                if attempted >= max_downloads:
                    return result(download_limit=True)
                attempted += 1
                try:
                    data = _activity_bytes(download, aid, validate, isolate=isolate_content_errors,
                                           unavailable_errors=unavailable_errors)
                except ActivityRejected as exc:
                    if not isolate_content_errors or str(exc) not in reasons:
                        raise
                    rejected += 1
                    reasons[str(exc)] += 1
                    continue
                downloaded += 1
                if _publish(root, aid, data):
                    written += 1
            if len(activities) < page_size:
                return result()
    return result(page_limit=True)



def _valid_activity_id(aid):
    return type(aid) is int and 1 <= aid <= MAX_ACTIVITY_ID


def _load_reconcile(root, page_size, max_pages):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        fd = os.open(_RECONCILE_STATE, flags, dir_fd=root)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        _private_file(info)
        if info.st_size > _MAX_RECONCILE_STATE_BYTES:
            raise ValueError("reconciliation checkpoint too large")
        raw = stream.read(_MAX_RECONCILE_STATE_BYTES + 1)
        if len(raw) != info.st_size:
            raise ValueError("reconciliation checkpoint size mismatch")
    try:
        state = json.loads(raw)
        if (not isinstance(state, dict) or set(state) != {
                "version", "page_size", "max_pages", "page_limit_reached", "remaining", "completed"}
                or type(state["version"]) is not int or state["version"] != 1
                or type(state["page_size"]) is not int or state["page_size"] != page_size
                or type(state["max_pages"]) is not int or state["max_pages"] != max_pages
                or type(state["page_limit_reached"]) is not bool
                or not isinstance(state["remaining"], list) or not isinstance(state["completed"], list)):
            raise ValueError
        ids = list(state["remaining"])
        for entry in state["completed"]:
            if (not isinstance(entry, list) or len(entry) != 2 or not _valid_activity_id(entry[0])
                    or not isinstance(entry[1], str) or not re.fullmatch(r"[0-9a-f]{64}", entry[1])):
                raise ValueError
            ids.append(entry[0])
        if (len(ids) > page_size * max_pages or not all(_valid_activity_id(aid) for aid in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError
    except (ValueError, TypeError, UnicodeError):
        # The checkpoint contains private IDs, never include parser details.
        raise ValueError("invalid reconciliation checkpoint") from None
    return state


def _save_reconcile(root, state):
    # Reuse reserved private part-name recovery under the same exclusive lock.
    # Atomic replace commits only after the immutable FIT has been fsynced.
    part = f".cloud-activity-part-{uuid.uuid4().hex}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(part, flags, 0o600, dir_fd=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(part, _RECONCILE_STATE, src_dir_fd=root, dst_dir_fd=root)
        os.fsync(root)
    finally:
        try:
            os.unlink(part, dir_fd=root)
        except FileNotFoundError:
            pass


def _reconcile_snapshot(client, page_size, max_pages):
    # Record exact IDs, not offsets to resume against a mutable remote listing.
    remaining = []
    seen = set()
    page_limit = True
    for page in range(max_pages):
        activities = client.get_activities(page * page_size, page_size)
        if not isinstance(activities, list) or len(activities) > page_size:
            raise ValueError("invalid activity page")
        for activity in activities:
            aid = activity.get("activityId") if isinstance(activity, dict) else None
            if not _valid_activity_id(aid):
                raise ValueError("invalid activity ID")
            if aid not in seen:
                remaining.append(aid)
                seen.add(aid)
        if len(activities) < page_size:
            page_limit = False
            break
    return {"version": 1, "page_size": page_size, "max_pages": max_pages,
            "page_limit_reached": page_limit, "remaining": remaining, "completed": []}


def reconcile(client, destination, download, *, page_size=20, max_pages=5,
              max_downloads=5, max_seconds=120, validate=None,
              isolate_content_errors=False, unavailable_errors=()):
    """Refresh a frozen, bounded activity-ID snapshot in restartable batches.

    This is not a remote snapshot transaction or full-history guarantee. A
    provider listing may shift during page discovery; recent polling and the
    next sweep discover new/reordered IDs. Once captured, no pending ID is
    dropped on retry or silently skipped when an export fails. `max_seconds`
    is a soft budget checked between operations, not an I/O timeout.
    """
    if (type(page_size) is not int or not 1 <= page_size <= _MAX_RECONCILE_IDS
            or type(max_pages) is not int or not 1 <= max_pages <= _MAX_RECONCILE_IDS
            or page_size * max_pages > _MAX_RECONCILE_IDS
            or type(max_downloads) is not int or not 1 <= max_downloads <= _MAX_RECONCILE_IDS
            or type(max_seconds) is not int or not 1 <= max_seconds <= 600):
        raise ValueError("invalid reconciliation bounds")
    deadline = time.monotonic() + max_seconds
    written = downloaded = rejected = attempted = 0
    reasons = {"missing_original": 0, "invalid_original": 0}
    with _private_root(destination) as root, _staging_lock(root):
        _index_artifacts(root)  # recover any abandoned private part names
        state = _load_reconcile(root, page_size, max_pages)
        if state is None:
            state = _reconcile_snapshot(client, page_size, max_pages)
            _save_reconcile(root, state)
        # Make at least one ID of progress even when listing or startup used
        # the soft budget, then return bounded pending rather than restarting.
        budget = min(max_downloads, len(state["remaining"]))
        while state["remaining"] and attempted < budget:
            if attempted and time.monotonic() >= deadline:
                break
            aid = state["remaining"][0]
            attempted += 1
            try:
                data = _activity_bytes(download, aid, validate, isolate=isolate_content_errors,
                                       unavailable_errors=unavailable_errors)
            except ActivityRejected as exc:
                if not isolate_content_errors or str(exc) not in reasons:
                    raise
                reasons[str(exc)] += 1
                # Retain the unresolved ID durably, but don't let it starve
                # other IDs in this frozen snapshot or count it as complete.
                rejected += 1
                state["remaining"].append(state["remaining"].pop(0))
                _save_reconcile(root, state)
                continue
            if _publish(root, aid, data):
                written += 1
            downloaded += 1
            state["completed"].append([aid, hashlib.sha256(data).hexdigest()])
            del state["remaining"][0]
            _save_reconcile(root, state)
        pending = len(state["remaining"])
        if not pending:
            # Every completed ID was previously validated and committed. Verify
            # that the same private bytes still exist before reporting success.
            # SHA-256 equality to those validated bytes is sufficient here.
            for aid, digest in state["completed"]:
                if hashlib.sha256(_read_artifact(root, f"{aid}-{digest}.fit")).hexdigest() != digest:
                    raise ValueError("reconciled artifact mismatch")
            os.unlink(_RECONCILE_STATE, dir_fd=root)
            os.fsync(root)
        return {"written": written, "downloaded": downloaded, "skipped": 0,
                "rejected": rejected, "attempted": attempted, "pending": pending,
                **{f"rejected_{k}": v for k, v in reasons.items()}, "page_limit_reached": state["page_limit_reached"],
                "download_limit_reached": bool(pending)}
