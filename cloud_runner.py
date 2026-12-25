"""Opt-in local wireless runner. Never invokes the native backup or its deployer."""
import argparse
from contextlib import contextmanager, ExitStack
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

INTERVALS = {"activities": 600, "wellness": 3600, "reconcile": 86400, "publish": 600}
AUTH_INTERVAL = 600
DEFAULT_ROOT = Path.home() / ".local/state/garmin-wireless"
# These durable markers deliberately do not advance last_success. On a
# restart they mean the prior process did not commit successful completion.
INTERRUPTED_STATUSES = ("in_progress", "awaiting_finalization")
STAGE_ADMISSION = "stage-admission.json"


def private_dir(path, *, create=False):
    path = Path(path).expanduser()
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("use an absolute, non-symlink directory")
    if create:
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
    for parent in path.parents:
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid())
                or (info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX))):
            raise PermissionError("untrusted directory ancestor")
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("private directory required")
    return path


def read_private_json(path, default=None):
    path = Path(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if default is not None:
            return default
        raise
    with os.fdopen(fd, "r", encoding="utf-8") as f:
        info = os.fstat(f.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 128 * 1024):
            raise PermissionError("invalid private JSON")
        return json.load(f)


def save_state(root, data, *, filename="runner-state.json"):
    fd, name = tempfile.mkstemp(dir=root, prefix=".state-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, sort_keys=True, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, root / filename)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextmanager
def runner_lock(root):
    fd = os.open(root / ".runner.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise PermissionError("invalid runner lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def stage_inventory(root):
    """Commit exact content-addressed files, excluding local checkpoints/locks."""
    from cloud_publish import _inventory
    paths = [root / name for name in ("activities", "wellness")]
    inventory = _inventory(*(path if os.path.lexists(path) else None for path in paths), None)
    encoded = json.dumps(sorted((name, digest, size) for name, (_, digest, size, _) in inventory.items()),
                         separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def stage_binding(root):
    from cloud_auth import _binding, private_store
    return _binding(private_store(root / "tokens"))


def admit_stage(root, account, *, allow_empty=False):
    current = read_private_json(root / STAGE_ADMISSION, {})
    if not current and allow_empty:
        for name in ("activities", "wellness"):
            path = root / name
            if os.path.lexists(path) and any(private_dir(path).iterdir()):
                raise PermissionError("unadmitted prior stage; quarantine required")
        return
    expected = {"schema": 1, "account_sha256": account, "state": "verified",
                "inventory_sha256": stage_inventory(root)}
    if current != expected:
        raise PermissionError("unverified or changed stage; quarantine required")


def begin_stage(root, account):
    admit_stage(root, account, allow_empty=True)
    # Persist before opening/submitting any provider acquisition. A crash or
    # failed final account check leaves the entire stage quarantined logically.
    save_state(root, {"schema": 1, "account_sha256": account, "state": "pending"},
               filename=STAGE_ADMISSION)


def finish_stage(root, account):
    pending = read_private_json(root / STAGE_ADMISSION)
    if pending != {"schema": 1, "account_sha256": account, "state": "pending"}:
        raise PermissionError("provider stage was not pending for the bound account")
    if stage_binding(root) != account:
        raise PermissionError("account binding changed during provider stage")
    save_state(root, {"schema": 1, "account_sha256": account, "state": "verified",
                      "inventory_sha256": stage_inventory(root)}, filename=STAGE_ADMISSION)


def quarantine_stage(root):
    """Operator recovery: preserve all staged data and old checkpoints, never publish it."""
    root = private_dir(root)
    with runner_lock(root):
        account = stage_binding(root)
        # If interrupted during recovery, the active stage remains blocked.
        save_state(root, {"schema": 1, "account_sha256": account, "state": "pending"},
                   filename=STAGE_ADMISSION)
        holding = Path(tempfile.mkdtemp(prefix="quarantine-", dir=root))
        for name in ("activities", "wellness", "runner-state.json"):
            source = root / name
            if os.path.lexists(source):
                os.rename(source, holding / name)
        # Do not reuse pending IDs, old success timestamps or staged artifacts.
        for name in ("activities", "wellness"):
            private_dir(root / name, create=True)
        fd = os.open(holding, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        # Empty fresh stage is safe, but still not publishable until a new
        # account-verified provider acquisition runs successfully.
        os.rename(root / STAGE_ADMISSION, holding / STAGE_ADMISSION)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def bound_publication(root, config):
    account = stage_binding(root)
    if (set(config) != {"config_path", "folder_id", "marker_sha256", "account_sha256", "state_root"}
            or config["account_sha256"] != account or config["state_root"] != str(root)):
        raise PermissionError("publication is not bound to this enrolled account and state root")
    admit_stage(root, account)


def due(state, stream, now):
    return now >= state.get(stream, {}).get("next_due", 0)


def activity_partial(stream, result):
    return (stream == "activities" and bool(result.get("rejected", 0))
            and not result.get("error", 0))


def record(state, stream, now, result, *, good):
    previous = state.get(stream, {})
    partial = activity_partial(stream, result) and not good
    progressing = partial or (stream in ("publish", "reconcile") and bool(result.get("pending", 0)) and not result.get("error", 0))
    failures = 0 if good or progressing else min(previous.get("failures", 0) + 1, 8)
    delay = (INTERVALS.get(stream, AUTH_INTERVAL) if good else 600 if progressing
             else min(21600, 600 * (2 ** failures)))
    state[stream] = {
        "last_attempt": now, "last_success": now if good else previous.get("last_success"),
        "status": ("bounded_window_completed" if result.get("page_limit_reached") else "completed") if good else "partial" if partial else "pending" if progressing else "incomplete", "counts": result,
        "failures": failures, "next_due": now + delay,
    }


def mark_attempt(state, stream, now, *, status="in_progress", counts=None):
    previous = state.get(stream, {})
    state[stream] = {
        "last_attempt": now, "last_success": previous.get("last_success"),
        "status": status, "counts": {} if counts is None else counts,
        "failures": previous.get("failures", 0), "next_due": now,
    }


def recover_attempts(state, now):
    """An interrupted stage is incomplete; preserve its older success time."""
    changed = False
    for name, entry in list(state.items()):
        if entry.get("status") in INTERRUPTED_STATUSES:
            last_attempt = entry.get("last_attempt", now)
            record(state, name, now, {"error": 1}, good=False)
            state[name]["last_attempt"] = last_attempt
            changed = True
    return changed


def execute_cycle(root, operations, *, selected=None, now=None, finish_provider=None):
    """Only execute due jobs; failed acquisition prevents publication for this cycle.
    operations are injected for offline qualification. Root lock serializes state.
    """
    root = private_dir(root)
    now = int(time.time()) if now is None else now
    with runner_lock(root):
        state = read_private_json(root / "runner-state.json", {})
        if recover_attempts(state, now):
            save_state(root, state)
        selected = set(operations) if selected is None else set(selected)
        failed = False
        provider_attempted = False
        provider_finished = False
        awaiting_finalization = {}
        def finalize_provider():
            nonlocal failed, provider_finished
            if provider_attempted and not provider_finished and finish_provider is not None:
                provider_finished = True
                try:
                    finish_provider()
                except Exception:
                    # The provider stage might have staged immutable data, but
                    # account validation/token persistence did not complete.
                    # None of its pending successes may become freshness.
                    for name in awaiting_finalization:
                        record(state, name, now, {"error": 1}, good=False)
                    record(state, "auth_session", now, {"error": 1}, good=False)
                    failed = True
                else:
                    for name, (counts, good) in awaiting_finalization.items():
                        record(state, name, now, counts, good=good)
                    record(state, "auth_session", now, {}, good=True)
                # Commit provider successes and auth finalization together,
                # atomically. A killed process leaves durable pending markers.
                save_state(root, state)
        # A provider or storage failure imposes a conservative global cooldown;
        # do not log back in or make requests just because the timer fired.
        if any(entry.get("counts", {}).get("error", 0)
               and not due(state, name, now) for name, entry in state.items()
               if name != "publish"):
            return state, False
        for name in INTERVALS:
            if name not in selected or name not in operations or not due(state, name, now):
                continue
            if name == "publish":
                finalize_provider()
            if name == "publish" and (failed or any(
                    state.get(stage, {}).get("status") in ("incomplete", *INTERRUPTED_STATUSES)
                    for stage in ("activities", "wellness", "reconcile", "auth_session"))):
                continue
            if name != "publish":
                if not provider_attempted and finish_provider is not None:
                    mark_attempt(state, "auth_session", now)
                provider_attempted = True
            mark_attempt(state, name, now)
            save_state(root, state)
            try:
                counts, good = operations[name]()
            except Exception:
                # Never persist or print upstream error text: could include tokens/PII.
                counts, good = {"error": 1}, False
            partial = activity_partial(name, counts) and not good
            if (good or partial) and name != "publish" and finish_provider is not None:
                awaiting_finalization[name] = (counts, good)
                mark_attempt(state, name, now, status="awaiting_finalization", counts=counts)
            else:
                record(state, name, now, counts, good=good)
            save_state(root, state)
            if not good:
                # A bounded reconciliation batch is deliberately pending, not
                # a provider/storage failure. After successful auth finalization,
                # immutable verified files may publish; the overall cycle still
                # reports incomplete reconciliation. All hard errors block writes.
                reconcile_pending = (name == "reconcile" and bool(counts.get("pending", 0))
                                     and not counts.get("error", 0))
                if not reconcile_pending and not partial:
                    failed = True
                # Fail closed on errors before further requests (especially throttling).
                if counts.get("error", 0):
                    break
        finalize_provider()
        considered = selected | {"auth_session"}
        return state, not failed and not any(
            state.get(name, {}).get("status") in ("incomplete", "partial", "pending", *INTERRUPTED_STATUSES)
            for name in considered)


def provider_operations(client, root, days, timezone=None):
    from cloud_acquisition import acquire, reconcile, validate_activity_fit
    from cloud_wellness import acquire_wellness, wellness_fetchers
    from garminconnect import (
        GarminConnectAuthenticationError, GarminConnectConnectionError,
        GarminConnectTooManyRequestsError, GarminConnectNotFoundError,
        GarminConnectConsentRequiredError,
    )

    activities = private_dir(root / "activities", create=True)
    wellness = private_dir(root / "wellness", create=True)

    def download(aid):
        return client.download_activity(str(aid), dl_fmt=client.ActivityDownloadFormat.ORIGINAL)

    def fetch_activities():
        # Normal polling checks the intended recent window and verifies staged IDs.
        result = acquire(client, activities, download, page_size=20, max_pages=1,
                         max_downloads=20, refresh_existing=False, validate=validate_activity_fit,
                         isolate_content_errors=True, unavailable_errors=(GarminConnectNotFoundError,))
        return result, not result.get("download_limit_reached", False) and not result.get("rejected", 0)

    def reconcile_activities():
        # Freeze up to 100 observed IDs; refresh at most five per activation.
        # A pending checkpoint is not successful reconciliation or freshness.
        result = reconcile(client, activities, download, page_size=20, max_pages=5,
                           max_downloads=5, max_seconds=120, validate=validate_activity_fit,
                           isolate_content_errors=True, unavailable_errors=(GarminConnectNotFoundError,))
        return result, not result.get("pending", 0)

    def fetch_wellness():
        end = dt.datetime.now(timezone).astimezone(timezone).date()
        start = end - dt.timedelta(days=days - 1)
        rows = acquire_wellness(
            wellness_fetchers(client), wellness, start, end,
            fatal_errors=(GarminConnectAuthenticationError, GarminConnectConnectionError,
                          GarminConnectTooManyRequestsError, GarminConnectConsentRequiredError),
            unavailable_errors=(GarminConnectNotFoundError,),
        )
        counts = {}
        for row in rows:
            status = row["status"]
            counts[status] = counts.get(status, 0) + 1
        return counts, not counts.get("error", 0)

    return {"activities": fetch_activities, "wellness": fetch_wellness,
            "reconcile": reconcile_activities}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    enroll = commands.add_parser("enroll", help="local interactive Garmin account enrollment")
    enroll.add_argument("--reauthenticate", action="store_true")
    commands.add_parser("status", help="report aggregate local runner state (no data values)")
    recover = commands.add_parser("quarantine-stage", help="preserve unverified stage and restart acquisition")
    recover.add_argument("--confirm", required=True, choices=["PRESERVE_UNVERIFIED_STAGE"])
    cycle = commands.add_parser("cycle", help="run due stages; local staging unless publication explicitly set")
    cycle.add_argument("--days", type=int, default=2)
    cycle.add_argument("--timezone", help="IANA account calendar timezone; defaults to host timezone")
    cycle.add_argument("--only", choices=["activities", "wellness", "reconcile", "publish"])
    cycle.add_argument("--publish-config", type=Path, help="private JSON with dedicated Drive binding")
    args = parser.parse_args(argv)
    # Defense against accidental execution of live/private CLI operations by
    # Actions; synthetic unit tests use injected functions. A separate OS
    # account/permission boundary is still required for actual credentials.
    if any(name in os.environ for name in ("CI", "GITHUB_ACTIONS", "RUNNER_NAME")):
        print("Wireless CLI is local-only; refusing CI execution.", file=sys.stderr)
        return 1
    if args.command == "cycle" and not 1 <= args.days <= 7:
        parser.error("--days must be 1–7")
    if args.command == "cycle" and args.only == "publish" and not args.publish_config:
        parser.error("--only publish requires --publish-config")
    os.umask(0o077)
    try:
        if args.command != "status":
            from cloud_pilot_install import runtime_admission
            runtime_admission()
            if args.root != DEFAULT_ROOT:
                raise PermissionError("live operation requires the installed private state root")
        root = private_dir(args.root, create=args.command == "enroll")
        if args.command == "enroll":
            from cloud_auth import enroll_interactive
            with runner_lock(root):
                enroll_interactive(root / "tokens", reauthenticate=args.reauthenticate)
            print("Enrollment complete; no synchronization or publication performed.")
            return 0
        if args.command == "status":
            print(json.dumps(read_private_json(root / "runner-state.json", {}), sort_keys=True))
            return 0
        if args.command == "quarantine-stage":
            if not sys.stdin.isatty() or not sys.stderr.isatty():
                raise PermissionError("private local terminal required")
            quarantine_stage(root)
            print("Unverified stage preserved; a new account-verified acquisition is required.")
            return 0
        from cloud_auth import authenticated_client
        # Authenticate lazily only when a provider stage is actually due.
        # Keep the authenticated client locked throughout the cycle.
        timezone = ZoneInfo(args.timezone) if args.timezone else None
        with ExitStack() as stack:
            provider = None
            session_account = None
            def dispatch(name):
                nonlocal provider, session_account
                if provider is None:
                    account = stage_binding(root)
                    # Refuse stale/uncommitted artifacts before opening a new
                    # session: later successful auth must not bless them.
                    admit_stage(root, account, allow_empty=True)
                    client = stack.enter_context(authenticated_client(root / "tokens"))
                    if stage_binding(root) != account:
                        raise PermissionError("account binding changed before acquisition")
                    begin_stage(root, account)
                    session_account = account
                    provider = provider_operations(client, root, args.days, timezone)
                return provider[name]()
            operations = {name: (lambda n=name: dispatch(n))
                          for name in ("activities", "wellness", "reconcile")}
            if args.publish_config:
                from cloud_publish import PublishConfig, publish
                private_dir(args.publish_config.parent)
                config = read_private_json(args.publish_config)
                target = PublishConfig(Path(config["config_path"]), config["folder_id"], config["marker_sha256"])
                from cloud_acquisition import validate_activity_fit
                def publish_stage():
                    bound_publication(root, config)
                    result = publish(target, root / "activities", root / "wellness",
                                     validate_fit=validate_activity_fit)
                    return result, not result.get("pending", 0)
                operations["publish"] = publish_stage
            def finish_provider():
                stack.close()
                if provider is None or session_account is None:
                    raise RuntimeError("provider session not established")
                finish_stage(root, session_account)
            state, ok = execute_cycle(root, operations, selected=[args.only] if args.only else None,
                                      finish_provider=finish_provider)
        print(json.dumps(state, sort_keys=True))
        return 0 if ok else 1
    except Exception:
        print("Wireless command incomplete; check private local enrollment, configuration and lock. No details logged.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
