"""Experimental cloud acquisition core. No network or Drive writes on import."""
import hashlib
import io
import os
from pathlib import Path
import tempfile
import zipfile

MAX_BYTES = 64 * 1024 * 1024

def fit_crc(data):
    """FIT CRC-16 (reflected polynomial 0xA001, initial zero)."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc

def original_fit(payload):
    if len(payload) > MAX_BYTES:
        raise ValueError("archive too large")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        files = [i for i in archive.infolist() if not i.is_dir() and i.filename.lower().endswith(".fit")]
        if len(files) != 1 or files[0].file_size > MAX_BYTES:
            raise ValueError("expected one bounded FIT")
        data = archive.read(files[0])
    if len(data) < 14 or data[0] not in (12, 14) or data[8:12] != b".FIT":
        raise ValueError("invalid FIT header")
    size = int.from_bytes(data[4:8], "little")
    if len(data) != data[0] + size + 2:
        raise ValueError("invalid FIT length")
    if data[0] == 14:
        header_crc = int.from_bytes(data[12:14], "little")
        if header_crc and fit_crc(data[:12]) != header_crc:
            raise ValueError("invalid FIT header CRC")
    if fit_crc(data[:-2]) != int.from_bytes(data[-2:], "little"):
        raise ValueError("invalid FIT file CRC")
    return data

def acquire(client, destination, download, *, page_size=20, max_pages=5):
    """Injected authenticated client and original-download callable.
    Store immutable content-addressed revisions; never touch native backups.
    """
    if not 1 <= page_size <= 100 or not 1 <= max_pages <= 100:
        raise ValueError("invalid pagination bounds")
    root = Path(destination)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    count = 0
    seen = set()
    for page in range(max_pages):
        activities = client.get_activities(page * page_size, page_size)
        for activity in activities:
            aid = activity["activityId"]
            if type(aid) is not int or aid <= 0:
                raise ValueError("invalid activity ID")
            if aid in seen:
                continue
            seen.add(aid)
            data = original_fit(download(aid))
            digest = hashlib.sha256(data).hexdigest()
            target = root / f"{aid}-{digest}.fit"
            if target.exists():
                if target.read_bytes() != data:
                    raise ValueError("existing artifact mismatch")
                continue
            fd, name = tempfile.mkstemp(dir=root)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.link(name, target)
                count += 1
            finally:
                os.unlink(name)
        if len(activities) < page_size:
            return {"written": count, "page_limit_reached": False}
    return {"written": count, "page_limit_reached": True}
