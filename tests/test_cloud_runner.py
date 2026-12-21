import tempfile
import unittest
from pathlib import Path
from cloud_runner import execute_cycle, private_dir, runner_lock, read_private_json

class RunnerTests(unittest.TestCase):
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
