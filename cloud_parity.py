"""Read-only, offline byte-parity diagnostics for scoped activity FIT copies.

This compares two operator-selected snapshots; it does not modify either
source or make claims about device identity, time coverage, or Drive state.
Only aggregate counters are emitted. Hashes and activity IDs stay in memory.
"""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import stat

CLOUD_NAME = re.compile(r"([1-9][0-9]*)-([0-9a-f]{64})\.fit")
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_FILES = 100_000
MAX_ENTRIES = 500_000


@dataclass
class Inventory:
    counts: Counter = field(default_factory=Counter)
    by_id: dict = field(default_factory=lambda: defaultdict(set))
    errors: Counter = field(default_factory=Counter)
    observed: int = 0
    # Only populated by the separately opted-in semantic diagnostic.
    decoded: dict = field(default_factory=dict, repr=False)

    def summary(self):
        return {
            "fit_files_observed": self.observed,
            "hashed_files": sum(self.counts.values()),
            "unique_contents": len(self.counts),
            "duplicate_files": sum(self.counts.values()) - len(self.counts),
            "errors": dict(sorted(self.errors.items())),
        }


def _signature(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _hash_regular(filename, before, *, capture=False, max_bytes=MAX_FILE_BYTES):
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("not_regular")
    if not 0 < before.st_size <= max_bytes:
        raise ValueError("invalid_size")
    # No following symlink leaves, nor blocking on an unexpected FIFO if
    # the directory changes after enumeration. Requires a trusted local
    # snapshot, not an adversarially writable parent directory.
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if _signature(opened) != _signature(before):
            raise ValueError("changed")
        digest = hashlib.sha256()
        read = 0
        data = bytearray() if capture else None
        while block := stream.read(1024 * 1024):
            read += len(block)
            if read > max_bytes:
                raise ValueError("invalid_size")
            digest.update(block)
            if capture:
                data.extend(block)
        if read != before.st_size or _signature(os.fstat(stream.fileno())) != _signature(opened):
            raise ValueError("changed")
    if _signature(filename.lstat()) != _signature(before):
        raise ValueError("changed")
    return (digest.hexdigest(), data) if capture else digest.hexdigest()


def _scan(root, *, cloud=False, summarize=None, max_files=MAX_FILES,
          max_entries=MAX_ENTRIES, max_bytes=MAX_FILE_BYTES, total_bytes=None):
    result = Inventory()
    try:
        info = root.lstat()
    except OSError:
        result.errors["root_unavailable"] += 1
        return result
    if not stat.S_ISDIR(info.st_mode):
        result.errors["invalid_root"] += 1
        return result

    def walk_error(_error):
        result.errors["directory_unreadable"] += 1

    entries = 0
    read_bytes = 0
    for directory, subdirs, files in os.walk(root, followlinks=False, onerror=walk_error):
        subdirs.sort()
        files.sort()
        entries += len(subdirs) + len(files)
        if entries > max_entries:
            result.errors["entry_limit_reached"] += 1
            break
        # Do not silently treat skipped directory symlinks as proof of coverage.
        for dirname in list(subdirs):
            child = Path(directory) / dirname
            try:
                if not stat.S_ISDIR(child.lstat().st_mode):
                    subdirs.remove(dirname)
                    result.errors["unsafe_directory"] += 1
            except OSError:
                subdirs.remove(dirname)
                result.errors["directory_unreadable"] += 1
        for name in files:
            if not name.lower().endswith(".fit"):
                continue
            result.observed += 1
            if result.observed > max_files:
                result.errors["file_limit_reached"] += 1
                return result
            path = Path(directory) / name
            match = CLOUD_NAME.fullmatch(name) if cloud else None
            if cloud and not match:
                result.errors["invalid_cloud_name"] += 1
                continue
            try:
                before = path.lstat()
                if total_bytes is not None:
                    read_bytes += before.st_size
                    if read_bytes > total_bytes:
                        result.errors["byte_budget_reached"] += 1
                        return result
                if summarize is None:
                    digest = _hash_regular(path, before, max_bytes=max_bytes)
                else:
                    digest, data = _hash_regular(path, before, capture=True, max_bytes=max_bytes)
            except OSError:
                result.errors["file_unreadable"] += 1
                continue
            except ValueError as error:
                result.errors[str(error)] += 1
                continue
            if cloud:
                aid, declared = match.groups()
                if digest != declared:
                    result.errors["cloud_hash_mismatch"] += 1
                    continue
                result.by_id[aid].add(digest)
            result.counts[digest] += 1
            if summarize is not None and digest not in result.decoded:
                try:
                    result.decoded[digest] = summarize(data)
                except Exception:
                    # Decoder errors may contain private data. Count only.
                    result.errors["semantic_decode_failed"] += 1
                    result.decoded[digest] = None
    # The root must still be the same directory after the scan. This is
    # not an atomic snapshot: operators must keep both inputs quiescent.
    try:
        if _signature(root.lstat()) != _signature(info):
            result.errors["root_changed"] += 1
    except OSError:
        result.errors["root_unavailable"] += 1
    return result


def compare(native_activity_dir, cloud_activity_dir):
    """Report exact-byte overlap only; never identify equivalence from names.

    Inputs must be distinct, non-overlapping, quiescent directories containing
    comparable activity FIT snapshots. Neither root may be a symlink.
    """
    native_root = Path(native_activity_dir)
    cloud_root = Path(cloud_activity_dir)
    try:
        n, c = native_root.resolve(), cloud_root.resolve()
        if n == c or n in c.parents or c in n.parents:
            return {"status": "incomplete", "reason": "overlapping_inputs"}
    except (OSError, RuntimeError):
        return {"status": "incomplete", "reason": "unresolvable_inputs"}
    native = _scan(native_root)
    cloud = _scan(cloud_root, cloud=True)
    nh, ch = set(native.counts), set(cloud.counts)
    shared = nh & ch
    native_only, cloud_only = nh - ch, ch - nh
    by_content = Counter(digest for revisions in cloud.by_id.values() for digest in revisions)
    cloud_cross_id = sum(count > 1 for count in by_content.values())
    mixed_ids = sum(bool(revisions & nh) and bool(revisions - nh)
                    for revisions in cloud.by_id.values())
    if native.errors or cloud.errors or not nh or not ch:
        status = "incomplete"
    elif native_only or cloud_only or cloud_cross_id:
        status = "differences_detected"
    else:
        status = "all_observed_bytes_match"

    return {
        "status": status,
        "scope": "operator_selected_activity_fit_snapshots",
        "identity": "not_verified",
        "calendar_coverage": "not_verified",
        "semantic_field_parity": "not_verified",
        "wellness_parity": "not_evaluated",
        "drive_publication": "not_verified",
        "seven_day_acceptance": "not_verified",
        "native": native.summary(),
        "cloud": {
            **cloud.summary(),
            "distinct_activity_ids": len(cloud.by_id),
            "ids_with_multiple_revisions": sum(len(v) > 1 for v in cloud.by_id.values()),
            "contents_referenced_by_multiple_ids": cloud_cross_id,
            "ids_with_matching_and_unmatched_revisions": mixed_ids,
            "ids_with_any_native_match": sum(bool(v & nh) for v in cloud.by_id.values()),
            "ids_without_native_match": sum(not (v & nh) for v in cloud.by_id.values()),
        },
        "overlap": {
            "matching_unique_contents": len(shared),
            "native_only_unique_contents": len(native_only),
            "cloud_only_unique_contents": len(cloud_only),
        },
        "missingness": {
            "native_empty_or_unavailable": not bool(nh),
            "cloud_empty_or_unavailable": not bool(ch),
            "native_inventory_has_errors": bool(native.errors),
            "cloud_inventory_has_errors": bool(cloud.errors),
        },
        "revision_selection": "none_all_preserved",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, required=True)
    parser.add_argument("--cloud", type=Path, required=True)
    args = parser.parse_args(argv)
    report = compare(args.native, args.cloud)
    print(json.dumps(report, indent=2, sort_keys=True))
    return {"all_observed_bytes_match": 0, "differences_detected": 1,
            "incomplete": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
