"""Pure/temp-fixture tests; never invoke systemd, pip, real Git or enrollment."""
import os
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from cloud_pilot_install import (
    Refused, SOURCES, UNIT_SOURCES, UNITS, assert_distinct_accounts, assert_unit,
    checked_path, check_source_files, expected_files, install, read_file,
    write_new, rollback, assert_onevm_receipt, onevm_identity, ONEVM_RECEIPT,
    ONEVM_SERVICE, ONEVM_TIMER,
)


REVISION = "a" * 40


class PilotInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.uid = os.getuid()
        self.files = {name: ("fixture " + name).encode() for name in SOURCES + UNIT_SOURCES}

    def test_distinct_accounts_and_runner_privileges(self):
        assert_distinct_accounts(1000, 1001, 1002, {"runner"})
        for accounts in ((1000, 1000, 1002), (1000, 1001, 1001), (0, 1001, 1002)):
            with self.subTest(accounts=accounts), self.assertRaises(Refused):
                assert_distinct_accounts(*accounts, {"runner"})
        with self.assertRaises(Refused):
            assert_distinct_accounts(1000, 1001, 1002, {"runner", "docker"})

    def onevm_fixture(self):
        controller = "/usr/local/sbin/home-controller-drain"
        service = Path("/etc/systemd/system") / ONEVM_SERVICE
        timer = Path("/etc/systemd/system") / ONEVM_TIMER
        files = {Path(controller): b"controller", service: b"service", timer: b"timer"}
        digest = lambda path: hashlib.sha256(files[Path(path)]).hexdigest()
        receipt = {"schema": "GORF_GARMIN_ONEVM_ISOLATION_V1", "repository": "dave0875/garminSync",
                   "revision": REVISION, "pilot_uid": 1001, "native_uid": 1000,
                   "run_id": 123, "job_id": 456, "checkout_sha": "b" * 40,
                   "controller_path": controller, "controller_sha256": digest(controller),
                   "service_sha256": digest(service), "timer_sha256": digest(timer),
                   "legacy_runner_disabled": True, "isolation_audited": True}
        statuses = {ONEVM_SERVICE: {"LoadState": "loaded", "FragmentPath": str(service),
                                    "DropInPaths": "", "User": "", "ExecStart": "argv[]= /usr/bin/python3 " + controller + " --project all ;"},
                    ONEVM_TIMER: {"LoadState": "loaded", "FragmentPath": str(timer),
                                  "DropInPaths": "", "ActiveState": "active", "UnitFileState": "enabled"}}
        return receipt, files, statuses

    def test_onevm_receipt_requires_exact_qualified_revision_accounts_and_audit(self):
        receipt, _, _ = self.onevm_fixture()
        assert_onevm_receipt(receipt, REVISION, 1001, 1000)
        for key, value in (("revision", "c" * 40), ("repository", "other/repo"),
                           ("native_uid", 1001), ("pilot_uid", 0), ("run_id", True),
                           ("job_id", 0), ("checkout_sha", "main"), ("legacy_runner_disabled", False),
                           ("isolation_audited", False), ("controller_path", "/tmp/controller"),
                           ("service_sha256", "bad")):
            with self.subTest(key=key), self.assertRaises(Refused):
                assert_onevm_receipt({**receipt, key: value}, REVISION, 1001, 1000)
        with self.assertRaises(Refused):
            assert_onevm_receipt(receipt, REVISION, 1000, 1000)

    def test_onevm_identity_binds_receipt_controller_and_loaded_systemd_units(self):
        receipt, files, statuses = self.onevm_fixture()
        def read(path, **kwargs):
            if path == ONEVM_RECEIPT:
                return json.dumps(receipt).encode()
            return files[path]
        def status(args, **kwargs):
            return SimpleNamespace(stdout="\n".join(f"{k}={v}" for k, v in statuses[args[2]].items()).encode())
        with patch("cloud_pilot_install.trusted_root_bytes", side_effect=read), \
                patch("cloud_pilot_install.command", side_effect=status):
            onevm_identity(REVISION, 1001, 1000)
            statuses[ONEVM_TIMER]["ActiveState"] = "inactive"
            with self.assertRaises(Refused):
                onevm_identity(REVISION, 1001, 1000)
            statuses[ONEVM_TIMER]["ActiveState"] = "active"
            statuses[ONEVM_SERVICE]["DropInPaths"] = "override"
            with self.assertRaises(Refused):
                onevm_identity(REVISION, 1001, 1000)
            statuses[ONEVM_SERVICE]["DropInPaths"] = ""
            statuses[ONEVM_SERVICE]["ExecStart"] += "other"
            files[Path(receipt["controller_path"])] = b"tampered"
            with self.assertRaises(Refused):
                onevm_identity(REVISION, 1001, 1000)

    def test_onevm_missing_root_receipt_refuses_without_inspecting_or_installing(self):
        with patch("cloud_pilot_install.trusted_root_bytes", side_effect=Refused("missing")), \
                patch("cloud_pilot_install.command") as cmd:
            with self.assertRaises(Refused):
                onevm_identity(REVISION, 1001, 1000)
            cmd.assert_not_called()

    def test_directory_protections(self):
        directory = self.home / "new"
        checked_path(directory, uid=self.uid, create=True, private=True)
        directory.chmod(0o755)
        with self.assertRaises(Refused):
            checked_path(directory, uid=self.uid, private=True)
        symlink = self.home / "link"
        symlink.symlink_to(directory)
        with self.assertRaises(Refused):
            checked_path(symlink, uid=self.uid)
        with self.assertRaises(Refused):
            checked_path(Path("relative"), uid=self.uid)

    def test_files_no_overwrite_or_hardlink(self):
        path = self.home / "file"
        write_new(path, b"original")
        self.assertEqual(read_file(path, self.uid), b"original")
        with self.assertRaises(FileExistsError):
            write_new(path, b"replacement")
        link = self.home / "hardlink"
        os.link(path, link)
        with self.assertRaises(Refused):
            read_file(path, self.uid)
        link.unlink()
        link.symlink_to(path)
        with self.assertRaises(Refused):
            read_file(link, self.uid)

    def test_revision_requires_full_exact_sha(self):
        with patch("cloud_pilot_install.command") as cmd:
            with self.assertRaises(Refused):
                expected_files(self.home, "main", self.uid)
            cmd.assert_not_called()
            cmd.return_value = SimpleNamespace(stdout=b"b" * 40 + b"\n")
            with self.assertRaises(Refused):
                expected_files(self.home, REVISION, self.uid)
            self.assertEqual(cmd.call_count, 1)

    def test_source_uses_git_blobs_and_allowlist(self):
        def fake(args, **kwargs):
            self.assertEqual(kwargs["env"]["GIT_NO_REPLACE_OBJECTS"], "1")
            if args[-1] == "HEAD":
                return SimpleNamespace(stdout=(REVISION + "\n").encode())
            self.assertIn("cat-file", args)
            return SimpleNamespace(stdout=self.files[args[-1].split(":", 1)[1]])
        with patch("cloud_pilot_install.command", side_effect=fake):
            self.assertEqual(expected_files(self.home, REVISION, self.uid), self.files)

    def test_unit_identity_disabled_and_override_checks(self):
        path = self.home / UNITS[0]
        status = {"LoadState": "loaded", "FragmentPath": str(path),
                  "UnitFileState": "static", "ActiveState": "inactive", "DropInPaths": ""}
        assert_unit(status, path, installed=True, stopped=True)
        for key, value in (("UnitFileState", "enabled"), ("ActiveState", "active"),
                           ("FragmentPath", "/etc/other.service"), ("DropInPaths", "override")):
            with self.subTest(key=key), self.assertRaises(Refused):
                assert_unit({**status, key: value}, path, installed=True, stopped=True)
        with self.assertRaises(Refused):
            assert_unit(status, path, installed=False)
        assert_unit({"LoadState": "not-found"}, path, installed=False)

    def test_install_refuses_preexisting_override(self):
        unit_dir = checked_path(self.home / ".config/systemd/user", uid=self.uid, create=True)
        (unit_dir / (UNITS[0] + ".d")).mkdir()
        with patch("cloud_pilot_install.command") as cmd:
            with self.assertRaises(Refused):
                install(self.home, self.uid, self.files, REVISION)
            cmd.assert_not_called()
        self.assertFalse((self.home / ".local/lib/garmin-wireless").exists())

    def make_install(self):
        root = checked_path(self.home / ".local/lib/garmin-wireless", uid=self.uid,
                            private=True, create=True)
        unit_dir = checked_path(self.home / ".config/systemd/user", uid=self.uid, create=True)
        for name, content in self.files.items():
            path = unit_dir / Path(name).name if name in UNIT_SOURCES else root / name
            write_new(path, content)
        write_new(root / "revision", (REVISION + "\n").encode())
        return root, unit_dir

    def test_idempotent_install_does_not_reinstall_or_enable(self):
        root, unit_dir = self.make_install()
        def unit_status(unit):
            return {"LoadState": "loaded", "FragmentPath": str(unit_dir / unit),
                    "UnitFileState": "static" if unit.endswith(".service") else "disabled",
                    "ActiveState": "inactive", "DropInPaths": ""}
        with patch("cloud_pilot_install.command") as cmd, \
                patch("cloud_pilot_install.check_runtime"), \
                patch("cloud_pilot_install.unit_status", side_effect=unit_status):
            self.assertIn("already installed", install(self.home, self.uid, self.files, REVISION))
            cmd.assert_not_called()
        self.assertEqual(read_file(root / "revision", self.uid), (REVISION + "\n").encode())

    def test_different_or_modified_revision_refuses(self):
        root, unit_dir = self.make_install()
        with self.assertRaises(Refused):
            check_source_files(root, unit_dir, self.files, "b" * 40, self.uid)
        (root / SOURCES[0]).write_bytes(b"changed")
        with self.assertRaises(Refused):
            check_source_files(root, unit_dir, self.files, REVISION, self.uid)

    def test_partial_install_no_replacement(self):
        root = checked_path(self.home / ".local/lib/garmin-wireless", uid=self.uid,
                            private=True, create=True)
        sentinel = root / "private"
        write_new(sentinel, b"keep")
        with patch("cloud_pilot_install.command") as cmd:
            with self.assertRaises(Refused):
                install(self.home, self.uid, self.files, REVISION)
            cmd.assert_not_called()
        self.assertEqual(read_file(sentinel, self.uid), b"keep")

    def test_rollback_only_stops_and_disables_optional_units(self):
        root, unit_dir = self.make_install()
        private = root / "retain"
        write_new(private, b"keep")
        def unit_status(unit):
            return {"LoadState": "loaded", "FragmentPath": str(unit_dir / unit),
                    "UnitFileState": "static" if unit.endswith(".service") else "disabled",
                    "ActiveState": "inactive", "DropInPaths": "reviewed-local-override"}
        with patch("cloud_pilot_install.command") as cmd, \
                patch("cloud_pilot_install.unit_status", side_effect=unit_status), \
                patch("builtins.print"):
            rollback(self.home, self.uid, self.files, REVISION)
            self.assertEqual([c.args[0] for c in cmd.call_args_list], [
                ["systemctl", "--user", "stop", UNITS[1]],
                ["systemctl", "--user", "stop", UNITS[0]],
                ["systemctl", "--user", "disable", UNITS[1]],
                ["systemctl", "--user", "disable", "--runtime", UNITS[1]],
            ])
        self.assertEqual(read_file(private, self.uid), b"keep")
