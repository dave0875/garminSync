"""Operator-local GORF staging installer; never enrolls, publishes, or starts units."""
import argparse
import contextlib
import fcntl
import grp
import json
import os
from pathlib import Path
import platform
import pwd
import re
import stat
import subprocess
import sys

NAME = "garmin-wireless"
UNITS = (NAME + ".service", NAME + ".timer")
SOURCES = ("cloud_acquisition.py", "cloud_auth.py", "cloud_bootstrap.py",
           "cloud_parity.py", "cloud_semantic_parity.py", "cloud_seven_day.py",
           "cloud_publish.py", "cloud_runner.py",
           "cloud_wellness.py", "requirements-cloud.txt")
UNIT_SOURCES = tuple("cloud/systemd/" + name for name in UNITS)
CONFIRM = "GORF_PRIVATE_PILOT_ISOLATION_VERIFIED"
PRIVILEGED_GROUPS = {"root", "sudo", "wheel", "admin", "docker", "lxd", "incus", "libvirt", "disk"}


class Refused(RuntimeError):
    """Expected sanitized refusal reason."""


def checked_path(path, *, uid, private=False, create=False):
    """Reject symlinks and writable/untrusted ancestors before creating directories."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or path.resolve() != path:
        raise Refused("Unsafe directory path.")
    for directory in reversed((path, *path.parents)):
        if not directory.exists():
            if not create:
                raise Refused("Required directory is missing.")
            directory.mkdir(mode=0o700)
        info = directory.lstat()
        sticky = info.st_uid == 0 and info.st_mode & stat.S_ISVTX
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, uid)
                or (info.st_mode & 0o022 and not sticky)):
            raise Refused("Unsafe directory owner or permissions.")
    if path.stat().st_uid != uid or (private and path.stat().st_mode & 0o077):
        raise Refused("Directory must be owned by this account with private permissions.")
    return path


def read_file(path, uid):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise Refused("Required private installed file is missing or unsafe.") from exc
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        if (not stat.S_ISREG(s.st_mode) or s.st_uid != uid or s.st_nlink != 1
                or s.st_mode & 0o077 or s.st_size > 1024 * 1024):
            raise Refused("Required installed file is not private and regular.")
        return f.read()


def write_new(path, content):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(content)
        output.flush()
        os.fsync(output.fileno())


def command(args, *, tolerate_failure=False, env=None, timeout=60):
    # Never echo command output: system or package-tool failures may contain private paths.
    try:
        result = subprocess.run(args, check=False, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Refused("A required local command failed or timed out.") from exc
    if result.returncode and not tolerate_failure:
        raise Refused("A required local command failed; inspect locally before retrying.")
    return result


def properties(data):
    return dict(line.split("=", 1) for line in data.decode("utf-8").splitlines() if "=" in line)


def assert_distinct_accounts(pilot, runner, native, runner_groups):
    if 0 in (pilot, runner, native) or len({pilot, runner, native}) != 3:
        raise Refused("Pilot, native and CI runner must be three distinct non-root OS accounts.")
    if PRIVILEGED_GROUPS.intersection(runner_groups):
        raise Refused("Runner has a potentially privileged group; resolve account isolation locally.")


def local_identity(runner_unit, native_user, confirmation):
    if (platform.system() != "Linux" or platform.machine() != "x86_64"
            or platform.node().split(".")[0].upper() != "GORF"
            or sys.version_info[:2] != (3, 12)):
        raise Refused("Run this operator-only command on GORF Linux x86_64 with Python 3.12.")
    if (not sys.stdin.isatty() or not sys.stderr.isatty() or os.getuid() != os.geteuid()
            or any(os.environ.get(key) for key in ("CI", "GITHUB_ACTIONS", "RUNNER_NAME", "SUDO_USER"))):
        raise Refused("Private local non-CI login terminal required; do not use sudo to run this command.")
    if confirmation != CONFIRM:
        raise Refused("Review and explicitly attest local account isolation first.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@-]*\.service", runner_unit):
        raise Refused("Specify the locally verified system-level runner service name.")
    status = properties(command(["systemctl", "show", runner_unit,
                                 "--property=LoadState,ActiveState,User,NoNewPrivileges,MainPID"]).stdout)
    if (status.get("LoadState") != "loaded" or status.get("ActiveState") != "active"
            or status.get("NoNewPrivileges") != "yes" or not status.get("User")):
        raise Refused("An active non-root runner service with NoNewPrivileges is required.")
    try:
        name = status["User"]
        runner = pwd.getpwuid(int(name)) if name.isdigit() else pwd.getpwnam(name)
        native = pwd.getpwnam(native_user)
        pilot = pwd.getpwuid(os.getuid())
        # Cross-check the actual runner process is executing with the declared account.
        pid = int(status["MainPID"])
        if pid <= 1 or Path(f"/proc/{pid}").stat().st_uid != runner.pw_uid:
            raise Refused("Runner process identity could not be verified.")
        groups = {grp.getgrgid(g).gr_name for g in os.getgrouplist(runner.pw_name, runner.pw_gid)}
    except (KeyError, ValueError, OSError) as exc:
        raise Refused("Account identity could not be verified.") from exc
    assert_distinct_accounts(pilot.pw_uid, runner.pw_uid, native.pw_uid, groups)
    # The operator separately audits ACLs, service-supplied groups, sudoers and native paths.
    home = checked_path(Path(pilot.pw_dir), uid=pilot.pw_uid, private=True)
    if Path(os.environ.get("HOME", "")) != home:
        raise Refused("Login HOME does not match the pilot account home.")
    return pilot.pw_uid, home


def expected_files(repo, revision, uid):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise Refused("Supply the exact 40-character reviewed commit SHA.")
    repo = checked_path(repo, uid=uid)
    # No personal/global Git config, remote operations, hooks, or working-tree source copies.
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0"}
    prefix = ["git", "-C", str(repo)]
    actual = command(prefix + ["rev-parse", "HEAD"], env=env).stdout.decode().strip()
    if actual != revision:
        raise Refused("Checkout HEAD does not match the reviewed revision.")
    files = {}
    for name in SOURCES + UNIT_SOURCES:
        blob = command(prefix + ["cat-file", "blob", f"{revision}:{name}"], env=env).stdout
        if len(blob) > 1024 * 1024:
            raise Refused("Qualified source file exceeds installation size bound.")
        files[name] = blob
    return files


def unit_status(name):
    result = command(["systemctl", "--user", "show", name,
                      "--property=LoadState,ActiveState,UnitFileState,FragmentPath,DropInPaths"],
                     tolerate_failure=True)
    info = properties(result.stdout)
    if info.get("LoadState") not in ("loaded", "not-found"):
        raise Refused("Pilot unit status unavailable, masked or invalid; inspect locally.")
    if result.returncode and info.get("LoadState") != "not-found":
        raise Refused("Pilot user manager status could not be established.")
    return info


def assert_unit(info, expected_path, *, installed, stopped=False, overrides=False):
    if installed:
        if info.get("LoadState") != "loaded" or info.get("FragmentPath") != str(expected_path):
            raise Refused("Pilot unit resolves to an unexpected fragment.")
        if not overrides and info.get("DropInPaths"):
            raise Refused("Unexpected pilot unit overrides; remove or review locally.")
        if stopped and (info.get("UnitFileState") not in ("static", "disabled")
                        or info.get("ActiveState") != "inactive"):
            raise Refused("Pilot units must be stopped and disabled before installation.")
    elif (info.get("LoadState") != "not-found" or info.get("FragmentPath")
          or info.get("DropInPaths") or info.get("UnitFileState") not in (None, "", "not-found")):
        raise Refused("Existing pilot unit or override must not be overwritten.")


def check_source_files(root, unit_dir, files, revision, uid):
    if read_file(root / "revision", uid) != (revision + "\n").encode():
        raise Refused("Different or incomplete installed revision; no automatic upgrade.")
    for name, content in files.items():
        path = unit_dir / Path(name).name if name in UNIT_SOURCES else root / name
        if read_file(path, uid) != content:
            raise Refused("Installed source or unit differs from qualified revision.")


def clean_env(home):
    return {"HOME": str(home), "PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8",
            "PIP_CONFIG_FILE": "/dev/null", "PYTHONNOUSERSITE": "1"}


def check_runtime(root, home, lock_bytes):
    python = root / "venv/bin/python"
    if not python.is_file():
        raise Refused("Pilot virtual environment is incomplete.")
    versions = {}
    for line in lock_bytes.decode().splitlines():
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([\w.-]+)==([\w.+-]+) --hash=sha256:[0-9a-f]{64}", line)
        if not match:
            raise Refused("Unexpected dependency lock format.")
        versions[match.group(1)] = match.group(2)
    command([str(python), "-I", "-m", "pip", "check"], env=clean_env(home))
    command([str(python), "-I", "-c", "import importlib.metadata as m, json, sys; "
             "assert sys.version_info[:2] == (3,12); "
             "expected=json.loads(sys.argv[1]); assert all(m.version(k)==v for k,v in expected.items())",
             json.dumps(versions)], env=clean_env(home))


@contextlib.contextmanager
def install_lock(parent, uid):
    fd = os.open(parent / ".garmin-wireless-install.lock", os.O_CREAT | os.O_RDWR |
                 os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_nlink != 1
                or info.st_mode & 0o077):
            raise Refused("Invalid pilot installer lock.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused("Another pilot installation/check is running.") from exc
        yield
    finally:
        os.close(fd)


def install(home, uid, files, revision):
    parent = checked_path(home / ".local/lib", uid=uid, create=True)
    unit_dir = checked_path(home / ".config/systemd/user", uid=uid, create=True)
    root = parent / NAME
    with install_lock(parent, uid):
        if root.exists() or root.is_symlink():
            checked_path(root, uid=uid, private=True)
            check_source_files(root, unit_dir, files, revision, uid)
            check_runtime(root, home, files["requirements-cloud.txt"])
            for unit in UNITS:
                assert_unit(unit_status(unit), unit_dir / unit, installed=True, stopped=True)
            return "Exact candidate already installed; no action taken."
        for unit in UNITS:
            if any(path.exists() or path.is_symlink()
                   for path in (unit_dir / unit, unit_dir / (unit + ".d"))):
                raise Refused("Existing pilot unit or override must not be overwritten.")
            assert_unit(unit_status(unit), unit_dir / unit, installed=False)
        # Build at the final path because virtualenv entrypoint shebangs are not relocatable.
        # A partial install is deliberately left for local inspection, never silently overwritten.
        root.mkdir(mode=0o700)
        for name in SOURCES:
            write_new(root / name, files[name])
        env = clean_env(home)
        command([sys.executable, "-I", "-m", "venv", str(root / "venv")], env=env, timeout=120)
        python = str(root / "venv/bin/python")
        command([python, "-I", "-m", "pip", "--isolated", "install", "--no-cache-dir",
                 "--disable-pip-version-check", "--index-url", "https://pypi.org/simple",
                 "--require-hashes", "--only-binary=:all:", "-r", str(root / "requirements-cloud.txt")],
                env=env, timeout=300)
        check_runtime(root, home, files["requirements-cloud.txt"])
        for name in UNIT_SOURCES:
            write_new(unit_dir / Path(name).name, files[name])
        command(["systemd-analyze", "--user", "verify", *(str(unit_dir / u) for u in UNITS)])
        command(["systemctl", "--user", "daemon-reload"])
        for unit in UNITS:
            assert_unit(unit_status(unit), unit_dir / unit, installed=True, stopped=True)
        write_new(root / "revision", (revision + "\n").encode())
        return "Exact candidate installed and units verified; timer remains disabled."


def check(home, uid, files, revision):
    parent = checked_path(home / ".local/lib", uid=uid)
    unit_dir = checked_path(home / ".config/systemd/user", uid=uid)
    root = checked_path(parent / NAME, uid=uid, private=True)
    with install_lock(parent, uid):
        check_source_files(root, unit_dir, files, revision, uid)
        check_runtime(root, home, files["requirements-cloud.txt"])
        states = {}
        for unit in UNITS:
            info = unit_status(unit)
            assert_unit(info, unit_dir / unit, installed=True)
            states[unit] = {"active": info.get("ActiveState"), "installed": info.get("UnitFileState")}
        print(json.dumps({"revision": revision, "units": states}, sort_keys=True))


def rollback(home, uid, files, revision):
    parent = checked_path(home / ".local/lib", uid=uid)
    unit_dir = checked_path(home / ".config/systemd/user", uid=uid)
    root = checked_path(parent / NAME, uid=uid, private=True)
    with install_lock(parent, uid):
        # Require known installed unit identity, but allow a locally added publishing override
        # during emergency rollback. Stop/disable only this optional timer and service.
        check_source_files(root, unit_dir, files, revision, uid)
        for unit in UNITS:
            assert_unit(unit_status(unit), unit_dir / unit, installed=True, overrides=True)
        command(["systemctl", "--user", "stop", UNITS[1]])
        command(["systemctl", "--user", "stop", UNITS[0]])
        command(["systemctl", "--user", "disable", UNITS[1]])
        command(["systemctl", "--user", "disable", "--runtime", UNITS[1]])
        for unit in UNITS:
            assert_unit(unit_status(unit), unit_dir / unit, installed=True, stopped=True, overrides=True)
        print("Pilot timer disabled, service stopped. Private data and native backup retained.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("install", "check", "rollback"))
    parser.add_argument("--repo", required=True, type=Path, help="private exact-commit Git checkout")
    parser.add_argument("--revision", required=True)
    parser.add_argument("--runner-unit", required=True, help="actual system-level CI runner service")
    parser.add_argument("--native-user", required=True, help="OS account owning native USB pipeline")
    parser.add_argument("--confirm-isolation", required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        uid, home = local_identity(args.runner_unit, args.native_user, args.confirm_isolation)
        files = expected_files(args.repo, args.revision, uid)
        if args.operation == "install":
            print(install(home, uid, files, args.revision))
        elif args.operation == "check":
            check(home, uid, files, args.revision)
        else:
            rollback(home, uid, files, args.revision)
        return 0
    except Refused as exc:
        print(str(exc), file=sys.stderr)
    except Exception:
        print("Pilot operation incomplete; inspect private local installation. No details logged.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
