import contextlib
import io
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from cloud_runner import (execute_cycle, private_dir, runner_lock, read_private_json, save_state, main,
                          begin_stage, finish_stage, admit_stage, bound_publication,
                          quarantine_stage, STAGE_ADMISSION)

class RunnerTests(unittest.TestCase):
    def stage_file(self, root, data=b"synthetic FIT"):
        folder = private_dir(root / "activities", create=True)
        path = folder / ("123-" + hashlib.sha256(data).hexdigest() + ".fit")
        path.write_bytes(data)
        path.chmod(0o600)
        return path

    def test_uncommitted_session_blocks_both_future_auth_and_publish_only(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); account = "a" * 64
            config = {"config_path": "/private/rclone.conf", "folder_id": "test", "marker_sha256": "c" * 64,
                      "account_sha256": account, "state_root": str(root)}
            with patch("cloud_runner.stage_binding", return_value=account):
                with self.assertRaises(PermissionError):
                    bound_publication(root, config)
                begin_stage(root, account)
                file = self.stage_file(root)
                self.assertEqual(read_private_json(root / STAGE_ADMISSION)["state"], "pending")
                with self.assertRaises(PermissionError):
                    begin_stage(root, account)
                with self.assertRaises(PermissionError):
                    bound_publication(root, config)
                quarantine_stage(root)
                self.assertFalse(file.exists())
                self.assertEqual(len(list(root.glob("quarantine-*/activities/*.fit"))), 1)
                with self.assertRaises(PermissionError):
                    bound_publication(root, config)
                begin_stage(root, account)
                self.stage_file(root)
                finish_stage(root, account)
                bound_publication(root, config)
                for wrong in ({**config, "account_sha256": "b" * 64}, {**config, "state_root": "/other"}):
                    with self.assertRaises(PermissionError):
                        bound_publication(root, wrong)
                self.stage_file(root, b"another unadmitted artifact")
                with self.assertRaises(PermissionError):
                    bound_publication(root, config)

    def test_existing_unadmitted_files_and_changed_account_are_never_promoted(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); account = "a" * 64
            self.stage_file(root)
            with self.assertRaises(PermissionError):
                begin_stage(root, account)
            with patch("cloud_runner.stage_binding", return_value=account):
                quarantine_stage(root)
            begin_stage(root, account)
            self.stage_file(root)
            with patch("cloud_runner.stage_binding", return_value="b" * 64), self.assertRaises(PermissionError):
                finish_stage(root, account)
            with self.assertRaises(PermissionError):
                admit_stage(root, account)

    def test_runtime_failure_refuses_live_operation_before_private_paths(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch("cloud_pilot_install.runtime_admission", side_effect=PermissionError), \
                patch("cloud_runner.private_dir") as directory:
            self.assertEqual(main(["cycle"]), 1)
            directory.assert_not_called()

    def test_cli_final_identity_failure_cannot_be_blessed_by_later_cycle(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); account = "a" * 64
            config = root / "publication.json"
            config.write_text(__import__("json").dumps({"config_path": str(root / "rclone.conf"),
                "folder_id": "test", "marker_sha256": "c" * 64, "account_sha256": account,
                "state_root": str(root)}))
            config.chmod(0o600)
            @contextlib.contextmanager
            def changed_account(*args, **kwargs):
                yield object()
                raise PermissionError("synthetic account changed after download")
            def acquisition():
                self.stage_file(root)
                private_dir(root / "wellness", create=True)
                return {"written": 1}, True
            with patch.dict(os.environ, {}, clear=True), \
                    patch("cloud_pilot_install.runtime_admission"), \
                    patch("cloud_runner.DEFAULT_ROOT", root), \
                    patch("cloud_runner.stage_binding", return_value=account), \
                    patch("cloud_auth.authenticated_client", side_effect=changed_account) as auth, \
                    patch("cloud_runner.provider_operations", return_value={"activities": acquisition}), \
                    patch("cloud_publish.publish") as publish, \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["cycle", "--only", "activities"]), 1)
                self.assertEqual(read_private_json(root / STAGE_ADMISSION)["state"], "pending")
                self.assertEqual(auth.call_count, 1)
                # Simulate operator resetting/recovering only runner freshness:
                # the independent admission gate must still refuse publication.
                save_state(root, {})
                self.assertEqual(main(["cycle", "--only", "publish", "--publish-config", str(config)]), 1)
                publish.assert_not_called()
                save_state(root, {})
                self.assertEqual(main(["cycle", "--only", "activities"]), 1)
                self.assertEqual(auth.call_count, 1)
    def test_rest_day_still_acquires_wellness(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []
            def op(name):
                return lambda: (calls.append(name) or {"written": 0}, True)
            ops = {name: op(name) for name in ("activities", "wellness")}
            execute_cycle(Path(d), ops, now=1000)
            self.assertEqual(calls, ["activities", "wellness"])
            execute_cycle(Path(d), ops, now=1600)
            self.assertEqual(calls, ["activities", "wellness", "activities"])
            execute_cycle(Path(d), ops, now=4600)
            self.assertEqual(calls[-2:], ["activities", "wellness"])

    def test_failure_does_not_publish_or_expose_exception(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            calls = []
            def bad():
                raise RuntimeError("private auth detail")
            state, ok = execute_cycle(root, {
                "activities": bad, "wellness": lambda: calls.append("wellness"),
                "publish": lambda: calls.append("publish")}, now=1000)
            self.assertFalse(ok)
            self.assertFalse(calls)
            self.assertIsNone(state["activities"]["last_success"])
            self.assertNotIn("private auth detail", str(state))
            self.assertGreater(state["activities"]["next_due"], 1600)
            self.assertEqual(read_private_json(root / "runner-state.json"), state)

    def test_incomplete_counts_prevent_publication(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []
            state, ok = execute_cycle(Path(d), {
                "wellness": lambda: ({"error": 2}, False),
                "publish": lambda: calls.append("publish")}, now=1000)
            self.assertFalse(ok)
            self.assertFalse(calls)

    def test_lock_prevents_overlap(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with runner_lock(root):
                with self.assertRaises(BlockingIOError):
                    execute_cycle(root, {}, now=1000)

    def test_public_root_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            root.chmod(0o755)
            with self.assertRaises(PermissionError):
                private_dir(root)

    def test_selected_stages_only(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []
            ops = {name: (lambda n=name: (calls.append(n) or {}, True))
                   for name in ("activities", "wellness", "publish")}
            execute_cycle(Path(d), ops, selected=["wellness"], now=1000)
            self.assertEqual(calls, ["wellness"])

    def test_cooldown_blocks_later_provider_and_publish(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            calls = []
            def bad():
                raise RuntimeError("private detail")
            execute_cycle(root, {"wellness": bad}, now=1000)
            ops = {"activities": lambda: calls.append("activity"),
                   "publish": lambda: calls.append("publish")}
            _, ok = execute_cycle(root, ops, now=1600)
            self.assertFalse(ok)
            self.assertFalse(calls)

    def test_provider_finalizer_failure_prevents_publication(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []
            def finalize():
                raise RuntimeError("private persistence error")
            state, ok = execute_cycle(Path(d), {
                "activities": lambda: ({"written": 1}, True),
                "publish": lambda: calls.append("publish")}, now=1000,
                finish_provider=finalize)
            self.assertFalse(ok)
            self.assertFalse(calls)
            self.assertEqual(state["auth_session"]["status"], "incomplete")
            self.assertEqual(state["activities"]["status"], "incomplete")
            self.assertIsNone(state["activities"]["last_success"])

    def test_success_not_durable_until_provider_finalization(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            def finalize():
                pending = read_private_json(root / "runner-state.json")
                for stage in ("activities", "wellness"):
                    self.assertEqual(pending[stage]["status"], "awaiting_finalization")
                    self.assertIsNone(pending[stage]["last_success"])
                self.assertEqual(pending["auth_session"]["status"], "in_progress")
            state, ok = execute_cycle(root, {
                "activities": lambda: ({"written": 1}, True),
                "wellness": lambda: ({"written": 2}, True),
                "publish": lambda: ({"pending": 0}, True),
            }, now=1000, finish_provider=finalize)
            self.assertTrue(ok)
            for stage in ("activities", "wellness", "auth_session", "publish"):
                self.assertEqual(state[stage]["last_success"], 1000)
            self.assertEqual(read_private_json(root / "runner-state.json"), state)

    def test_failed_finalizer_preserves_older_success(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ops = {"activities": lambda: ({"written": 1}, True)}
            execute_cycle(root, ops, now=1000, finish_provider=lambda: None)
            def fail():
                raise RuntimeError("private persistence detail")
            state, ok = execute_cycle(root, ops, now=1600, finish_provider=fail)
            self.assertFalse(ok)
            self.assertEqual(state["activities"]["last_success"], 1000)
            self.assertEqual(state["auth_session"]["last_success"], 1000)
            self.assertGreater(state["activities"]["next_due"], 1600)

    def test_interrupted_finalization_recovered_with_no_false_freshness(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            calls = []
            ops = {"activities": lambda: ({"written": 1}, True),
                   "publish": lambda: (calls.append("publish") or {}, True)}
            execute_cycle(root, ops, now=1000, finish_provider=lambda: None)
            calls.clear()
            def interrupted():
                raise SystemExit(15)
            with self.assertRaises(SystemExit):
                execute_cycle(root, ops, now=1600, finish_provider=interrupted)
            pending = read_private_json(root / "runner-state.json")
            self.assertEqual(pending["activities"]["last_success"], 1000)
            self.assertEqual(pending["activities"]["status"], "awaiting_finalization")
            self.assertEqual(pending["auth_session"]["status"], "in_progress")
            state, ok = execute_cycle(root, ops, now=1601, finish_provider=lambda: None)
            self.assertFalse(ok)
            self.assertFalse(calls)
            self.assertEqual(state["activities"]["last_success"], 1000)
            self.assertEqual(state["activities"]["last_attempt"], 1600)
            self.assertEqual(state["activities"]["status"], "incomplete")
            self.assertEqual(state["auth_session"]["status"], "incomplete")
            retry = max(state["activities"]["next_due"], state["auth_session"]["next_due"])
            state, ok = execute_cycle(root, ops, now=retry, finish_provider=lambda: None)
            self.assertTrue(ok)
            self.assertEqual(calls, ["publish"])
            self.assertEqual(state["activities"]["last_success"], retry)

    def test_interrupted_acquisition_attempt_is_recovered(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            def interrupted():
                raise SystemExit(15)
            with self.assertRaises(SystemExit):
                execute_cycle(root, {"wellness": interrupted}, now=1000,
                              finish_provider=lambda: None)
            state = read_private_json(root / "runner-state.json")
            self.assertEqual(state["wellness"]["status"], "in_progress")
            self.assertIsNone(state["wellness"]["last_success"])
            state, ok = execute_cycle(root, {}, now=1001, finish_provider=lambda: None)
            self.assertFalse(ok)
            self.assertEqual(state["wellness"]["status"], "incomplete")
            self.assertIsNone(state["wellness"]["last_success"])

    def test_reconcile_error_retry_not_delayed_by_one_day(self):
        with tempfile.TemporaryDirectory() as d:
            state, ok = execute_cycle(Path(d), {"reconcile": lambda: ({"error": 1}, False)}, now=1000)
            self.assertFalse(ok)
            self.assertLess(state["reconcile"]["next_due"], 1000 + 86400)

    def test_bounded_publish_progress_without_error_backoff(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state, ok = execute_cycle(root, {"publish": lambda: ({"pending": 11}, False)}, now=1000)
            self.assertFalse(ok)
            self.assertEqual(state["publish"]["next_due"], 1600)
            self.assertEqual(state["publish"]["status"], "pending")
            self.assertIsNone(state["publish"]["last_success"])
            state, ok = execute_cycle(root, {"publish": lambda: ({"pending": 0}, True)}, now=1600)
            self.assertTrue(ok)
            self.assertEqual(state["publish"]["last_success"], 1600)

    def test_reconciliation_pending_retries_soon_without_false_freshness_and_publishes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            calls = []
            def publish():
                calls.append("publish")
                return {"pending": 0}, True
            state, ok = execute_cycle(root, {
                "activities": lambda: ({"written": 1}, True),
                "wellness": lambda: ({"written": 1}, True),
                "reconcile": lambda: ({"pending": 95}, False),
                "publish": publish,
            }, now=1000, finish_provider=lambda: calls.append("finalized"))
            self.assertFalse(ok)
            self.assertEqual(calls, ["finalized", "publish"])
            self.assertEqual(state["reconcile"]["status"], "pending")
            self.assertEqual(state["reconcile"]["next_due"], 1600)
            self.assertEqual(state["reconcile"]["failures"], 0)
            self.assertIsNone(state["reconcile"]["last_success"])
            self.assertEqual(state["publish"]["last_success"], 1000)
            state, ok = execute_cycle(root, {
                "reconcile": lambda: ({"pending": 0, "page_limit_reached": True}, True),
            }, now=1600, finish_provider=lambda: None)
            self.assertTrue(ok)
            self.assertEqual(state["reconcile"]["status"], "bounded_window_completed")
            self.assertEqual(state["reconcile"]["next_due"], 1600 + 86400)
            self.assertEqual(state["reconcile"]["last_success"], 1600)

    def test_reconciliation_pending_does_not_bypass_auth_finalizer_failure(self):
        with tempfile.TemporaryDirectory() as d:
            def finalize():
                raise RuntimeError("synthetic persistence failure")
            state, ok = execute_cycle(Path(d), {
                "reconcile": lambda: ({"pending": 95}, False),
                "publish": lambda: self.fail("should not publish"),
            }, now=1000, finish_provider=finalize)
            self.assertFalse(ok)
            self.assertNotIn("publish", state)
            self.assertEqual(state["auth_session"]["status"], "incomplete")


    def test_cli_refuses_private_operations_in_ci_before_accessing_paths(self):
        for marker in ("CI", "GITHUB_ACTIONS", "RUNNER_NAME"):
            for command in ("status", "enroll", "cycle"):
                with self.subTest(marker=marker, command=command):
                    with patch.dict(os.environ, {marker: ""}, clear=True), \
                            patch("cloud_runner.private_dir") as directory, \
                            patch("cloud_runner.read_private_json") as private_read, \
                            contextlib.redirect_stderr(io.StringIO()) as stderr:
                        self.assertEqual(main(["--root", "/unread/private", command]), 1)
                    directory.assert_not_called()
                    private_read.assert_not_called()
                    self.assertIn("refusing CI execution", stderr.getvalue())

class IsolatedActivityTests(unittest.TestCase):
    def test_partial_activity_allows_wellness_and_verified_publish_but_not_freshness(self):
        from cloud_runner import execute_cycle
        with tempfile.TemporaryDirectory() as d:
            calls=[]
            state, ok=execute_cycle(Path(d), {
                "activities":lambda: ({"written":3,"rejected":1},False),
                "wellness":lambda: (calls.append("wellness") or {"completed":2},True),
                "publish":lambda: (calls.append("publish") or {"pending":0},True),
            },now=1000,finish_provider=lambda:calls.append("finalized"))
            self.assertFalse(ok)
            self.assertEqual(calls,["wellness","finalized","publish"])
            self.assertEqual(state["activities"]["status"],"partial")
            self.assertIsNone(state["activities"]["last_success"])
            self.assertEqual(state["wellness"]["last_success"],1000)
            self.assertEqual(state["publish"]["last_success"],1000)
    def test_partial_activity_failed_account_finalization_blocks_publish(self):
        from cloud_runner import execute_cycle
        with tempfile.TemporaryDirectory() as d:
            def fail():
                raise PermissionError("account finalization failed")
            state,ok=execute_cycle(Path(d),{
                "activities":lambda: ({"written":3,"rejected":1},False),
                "publish":lambda:self.fail("must not publish unverified stage"),
            },now=1000,finish_provider=fail)
            self.assertFalse(ok)
            self.assertEqual(state["activities"]["status"],"incomplete")
            self.assertEqual(state["auth_session"]["status"],"incomplete")
