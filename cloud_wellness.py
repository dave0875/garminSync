"""Offline-testable wellness acquisition. No network dependency on import."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import tempfile

METRICS = ("sleep", "hrv", "resting_hr", "stress", "body_battery", "training")

def acquire_wellness(fetchers, destination, start, end):
    """Fetch each metric independently; preserve raw JSON revisions.
    Callers supply date-keyed adapters. None means unavailable, not zero.
    """
    if type(start) is not dt.date or type(end) is not dt.date:
        raise ValueError("expected dates")
    days = (end - start).days + 1
    if not 1 <= days <= 31:
        raise ValueError("date range must contain 1–31 days")
    root = Path(destination)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    results = []
    for offset in range(days):
        day = (start + dt.timedelta(days=offset)).isoformat()
        for metric in METRICS:
            status = "unsupported"
            if metric in fetchers:
                try:
                    value = fetchers[metric](day)
                    if value is None:
                        status = "unavailable"
                    else:
                        data = json.dumps({"date": day, "metric": metric, "source": "cloud", "payload": value}, sort_keys=True, allow_nan=False).encode()
                        target = root / f"{day}-{metric}-{hashlib.sha256(data).hexdigest()}.json"
                        fd, name = tempfile.mkstemp(dir=root)
                        try:
                            with os.fdopen(fd, "wb") as stream:
                                stream.write(data)
                                stream.flush()
                                os.fsync(stream.fileno())
                            try:
                                os.link(name, target)
                                status = "written"
                            except FileExistsError:
                                if target.read_bytes() != data:
                                    raise ValueError("artifact mismatch")
                                status = "unchanged"
                        finally:
                            os.unlink(name)
                except Exception:
                    # Never expose upstream exception strings containing private data.
                    status = "error"
            results.append({"date": day, "metric": metric, "status": status})
    return results
