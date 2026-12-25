import hashlib
import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from cloud_publish import MARKER, REMOTE, PublishConfig, PublishError, publish, _rclone


def digest(data):
    return hashlib.sha256(data).hexdigest()


class FakeDrive:
    def __init__(self, marker):
        self.objects = {MARKER: marker}
        self.commands = []
        self.extra = []
        self.corrupt_upload = False
        self.omit_upload = False
        self.omit_hashes = False
        self.changed_marker = False

    def __call__(self, argv, *, timeout):
        assert argv[0] == "/usr/bin/rclone"
        assert "--config" in argv and "--drive-skip-shortcuts" in argv
        assert "--retries" in argv and "--tpslimit" in argv
        assert timeout <= 120
        command = next(c for c in argv if c in ("lsjson", "hashsum", "copyto"))
        self.commands.append(command)
        if command == "lsjson":
            return json.dumps([dict(Name=name, Path=name, IsDir=False, Size=len(data),
                                    Hashes={} if self.omit_hashes else {"sha256": digest(data)})
                               for name, data in self.objects.items()] + self.extra).encode()
        if command == "hashsum":
            assert "--download" in argv
            name = next(a.split(":", 1)[1] for a in argv if a.startswith(REMOTE + ":"))
            return (digest(self.objects[name]) + "  " + name + "\n").encode()
        assert "--immutable" in argv and "--checksum" in argv
        index = argv.index("copyto")
        source, destination = Path(argv[index + 1]), argv[index + 2]
        assert destination.startswith(REMOTE + ":")
        name = destination.split(":", 1)[1]
        assert name not in self.objects
        assert source.stat().st_mode & 0o077 == 0
        if not self.omit_upload:
            self.objects[name] = source.read_bytes() + (b"!" if self.corrupt_upload else b"")
        if self.changed_marker:
            self.objects[MARKER] = b"!" * 32
        return b""


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.config_dir = root / "config"
        self.config_dir.mkdir(mode=0o700)
        self.activities = root / "activities"
        self.activities.mkdir(mode=0o700)
        self.wellness = root / "wellness"
        self.wellness.mkdir(mode=0o700)
        self.path = self.config_dir / "rclone.conf"
        self.folder_id = "Dedicated_folder_id123456789"
        self.marker = b"m" * 32
        self.config = PublishConfig(self.path, self.folder_id, digest(self.marker))
        self.config_file()
        self.drive = FakeDrive(self.marker)

    def config_file(self, extra="", folder_id=None, remote=REMOTE):
        self.path.write_text(f"[{remote}]\ntype = drive\nroot_folder_id = {folder_id or self.folder_id}\n"
                             "scope = drive.file\nclient_id = synthetic-id\ntoken = synthetic-secret\n" + extra)
        self.path.chmod(0o600)

    def stage(self, root, prefix, ext, data):
        path = root / f"{prefix}-{digest(data)}.{ext}"
        path.write_bytes(data)
        path.chmod(0o600)
        return path

    def publish(self):
        return publish(self.config, self.activities, self.wellness, runner=self.drive)

    def test_publish_and_idempotence(self):
        activity = self.stage(self.activities, "123", "fit", b"synthetic")
        self.stage(self.wellness, "2026-01-01-hrv", "json", b"synthetic json")
        (self.wellness / ".state").write_text("do not upload")
        self.assertEqual(self.publish(), {"verified": 2, "uploaded": 2, "matched": 0, "pending": 0})
        self.assertEqual(self.drive.objects["activity-" + activity.name], b"synthetic")
        self.assertEqual(self.drive.commands.count("copyto"), 2)
        self.assertEqual(self.drive.commands.count("hashsum"), 6)  # markers incl each upload + uploads
        self.assertEqual(self.publish(), {"verified": 0, "uploaded": 0, "matched": 2, "pending": 0})
        self.assertEqual(self.drive.commands.count("copyto"), 2)

    def test_revision_preserves_previous(self):
        old = self.stage(self.activities, "123", "fit", b"old")
        self.publish()
        new = self.stage(self.activities, "123", "fit", b"new")
        self.assertEqual(self.publish(), {"verified": 1, "uploaded": 1, "matched": 1, "pending": 0})
        self.assertEqual(self.drive.objects["activity-" + old.name], b"old")
        self.assertEqual(self.drive.objects["activity-" + new.name], b"new")

    def test_bad_pin_has_zero_commands(self):
        self.config_file(folder_id="Wrong_folder_id123456789")
        with self.assertRaises(PublishError):
            self.publish()
        self.assertEqual(self.drive.commands, [])

    def test_native_alias_refused(self):
        self.config_file(remote="gdrive")
        with self.assertRaises(PublishError):
            self.publish()
        self.assertEqual(self.drive.commands, [])

    def test_unknown_config_override_refused(self):
        self.config_file(extra="impersonate = other@example.invalid\n")
        with self.assertRaises(PublishError):
            self.publish()
        self.assertEqual(self.drive.commands, [])

    def test_wrong_marker_no_upload(self):
        self.stage(self.activities, "123", "fit", b"data")
        self.drive.objects[MARKER] = b"w" * 32
        with self.assertRaisesRegex(PublishError, "proof mismatch"):
            self.publish()
        self.assertNotIn("copyto", self.drive.commands)

    def test_native_content_refused(self):
        self.drive.extra.append(dict(Name="Fenix8_Backup", Path="Fenix8_Backup", IsDir=True, Size=-1))
        with self.assertRaises(PublishError):
            self.publish()
        self.assertNotIn("copyto", self.drive.commands)

    def test_duplicate_remote_name_refused(self):
        self.drive.extra.append(dict(Name=MARKER, Path=MARKER, IsDir=False, Size=32))
        with self.assertRaises(PublishError):
            self.publish()
        self.assertNotIn("copyto", self.drive.commands)

    def test_conflict_fails_before_any_upload(self):
        old = self.stage(self.activities, "123", "fit", b"old")
        self.stage(self.activities, "456", "fit", b"new")
        self.drive.objects["activity-" + old.name] = b"bad"
        with self.assertRaises(PublishError):
            self.publish()
        self.assertNotIn("copyto", self.drive.commands)

    def test_bad_local_hash_fails_before_remote(self):
        artifact = self.stage(self.activities, "123", "fit", b"old")
        artifact.write_bytes(b"bad")
        with self.assertRaises(PublishError):
            self.publish()
        self.assertEqual(self.drive.commands, [])

    def test_private_symlink_and_hardlink(self):
        artifact = self.stage(self.activities, "123", "fit", b"data")
        outside = self.config_dir / "elsewhere"
        artifact.rename(outside)
        artifact.symlink_to(outside)
        with self.assertRaises(PublishError):
            self.publish()
        artifact.unlink()
        os.link(outside, artifact)
        with self.assertRaises(PublishError):
            self.publish()
        self.assertEqual(self.drive.commands, [])

    def test_invalid_config_permissions_and_symlink(self):
        self.path.chmod(0o644)
        with self.assertRaises(PublishError):
            self.publish()
        self.path.chmod(0o600)
        other = self.config_dir / "another"
        self.path.rename(other)
        self.path.symlink_to(other)
        with self.assertRaises(PublishError):
            self.publish()
        self.assertEqual(self.drive.commands, [])

    def test_bad_remote_upload_never_verified(self):
        self.stage(self.activities, "123", "fit", b"data")
        self.drive.corrupt_upload = True
        with self.assertRaises(PublishError):
            self.publish()
        self.assertIn("copyto", self.drive.commands)

    def test_copy_success_without_object_never_verified(self):
        self.stage(self.activities, "123", "fit", b"data")
        self.drive.omit_upload = True
        with self.assertRaises(PublishError):
            self.publish()

    def test_marker_rechecked_after_transfer(self):
        self.stage(self.activities, "123", "fit", b"data")
        self.drive.changed_marker = True
        with self.assertRaisesRegex(PublishError, "proof mismatch"):
            self.publish()

    def test_missing_metadata_hash_downloads(self):
        self.stage(self.activities, "123", "fit", b"data")
        self.publish()
        self.drive.commands.clear()
        self.drive.omit_hashes = True
        self.assertEqual(self.publish(), {"verified": 1, "uploaded": 0, "matched": 0, "pending": 0})
        self.assertEqual(self.drive.commands.count("hashsum"), 3)

    def test_sanitizes_runner_exception(self):
        def broken(*args, **kwargs):
            raise RuntimeError("token: private secret")
        with self.assertRaises(PublishError) as ctx:
            publish(self.config, None, None, runner=broken)
        self.assertNotIn("secret", str(ctx.exception))

    def test_inherited_rclone_environment_removed(self):
        with patch.dict(os.environ, {"RCLONE_CONFIG": "private", "RCLONE_DRIVE_ROOT_FOLDER_ID": "wrong"}):
            with patch("cloud_publish.subprocess.run", return_value=subprocess.CompletedProcess([], 0, b"{}", b"")) as run:
                _rclone(["/usr/bin/rclone", "lsjson"], timeout=1)
                env = run.call_args.kwargs["env"]
                self.assertNotIn("RCLONE_CONFIG", env)
                self.assertNotIn("RCLONE_DRIVE_ROOT_FOLDER_ID", env)

    def test_bounded_batch_and_durable_receipt(self):
        for aid in ("1", "2", "3"):
            self.stage(self.activities, aid, "fit", aid.encode())
        outcomes = [publish(self.config, self.activities, None, runner=self.drive, max_uploads=1)
                    for _ in range(3)]
        self.assertEqual([r["pending"] for r in outcomes], [2, 1, 0])
        self.assertEqual(self.drive.commands.count("copyto"), 3)

    def test_optional_semantic_validation_rejects_before_publication(self):
        self.stage(self.activities, "1", "fit", b"bad")
        with self.assertRaisesRegex(PublishError, "semantic validation"):
            publish(self.config, self.activities, None, runner=self.drive,
                    validate_fit=lambda data: False)
        self.assertEqual(self.drive.commands, [])

    def test_lock_rejects_concurrent_run(self):
        lock = self.config_dir / ".publish.lock"
        lock.touch(mode=0o600)
        with lock.open("rb") as descriptor:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(PublishError, "already running"):
                self.publish()
        self.assertEqual(self.drive.commands, [])

    @unittest.skipUnless(Path("/usr/bin/rclone").is_file(), "rclone not installed")
    def test_real_rclone_local_transport_only(self):
        remote = self.config_dir / "synthetic-remote"
        remote.mkdir(mode=0o700)
        (remote / MARKER).write_bytes(self.marker)
        self.stage(self.activities, "123", "fit", b"synthetic")
        self.stage(self.wellness, "2026-01-01-hrv", "json", b"synthetic")
        def local_runner(argv, *, timeout):
            # Substitute only the fixed, validated remote path with a local
            # fixture. Explicit empty config protects against real remotes.
            argv = list(argv)
            argv[argv.index("--config") + 1] = os.devnull
            for i, arg in enumerate(argv):
                if arg.startswith(REMOTE + ":"):
                    argv[i] = str(remote / arg.split(":", 1)[1])
            return _rclone(argv, timeout=timeout)
        self.assertEqual(publish(self.config, self.activities, self.wellness, runner=local_runner),
                         {"verified": 2, "uploaded": 2, "matched": 0, "pending": 0})
        self.assertEqual(publish(self.config, self.activities, self.wellness, runner=local_runner),
                         {"verified": 0, "uploaded": 0, "matched": 2, "pending": 0})

    def test_zero_artifacts_never_uploads(self):
        self.assertEqual(self.publish(), {"verified": 0, "uploaded": 0, "matched": 0, "pending": 0})
        self.assertNotIn("copyto", self.drive.commands)


if __name__ == "__main__":
    unittest.main()
