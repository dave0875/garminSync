import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cloud_acquisition import reconcile
from test_cloud_acquisition import Client, payload, fit


class ReconciliationTests(unittest.TestCase):
    def test_bounded_resume_uses_frozen_ids_even_if_remote_order_changes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            requested = []
            download = lambda aid: requested.append(aid) or payload()
            first = Client((1, 2, 3, 3, 4))
            args = {"page_size": 2, "max_pages": 3, "max_downloads": 2}
            result = reconcile(first, root, download, **args)
            self.assertEqual(first.calls, [(0, 2), (2, 2), (4, 2)])
            self.assertEqual(requested, [1, 2])
            self.assertEqual(result["pending"], 2)
            self.assertTrue(result["download_limit_reached"])
            state = root / ".cloud-reconcile.json"
            self.assertEqual(state.stat().st_mode & 0o777, 0o600)
            shifted = Client((8, 9, 1))
            result = reconcile(shifted, root, download, **args)
            self.assertEqual(shifted.calls, [])  # resume the prior observed IDs
            self.assertEqual(requested, [1, 2, 3, 4])
            self.assertFalse(result["download_limit_reached"])
            self.assertFalse(result["page_limit_reached"])
            self.assertFalse(state.exists())
            self.assertEqual(len(list(root.glob("*.fit"))), 4)
            reconcile(shifted, root, download, **args)
            self.assertEqual(shifted.calls, [(0, 2), (2, 2)])  # new sweep
            self.assertEqual(requested[-2:], [8, 9])

    def test_failed_export_resumes_current_id_and_preserves_prior_revision(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            requested = []
            def download(aid):
                requested.append(aid)
                if aid == 2:
                    raise RuntimeError("synthetic provider failure")
                return payload(b"first")
            with self.assertRaises(RuntimeError):
                reconcile(Client((1, 2, 3)), root, download)
            self.assertEqual(requested, [1, 2])
            self.assertEqual(len(list(root.glob("1-*.fit"))), 1)
            self.assertFalse(list(root.glob("2-*.fit")))
            result = reconcile(Client(()), root, lambda aid: requested.append(aid) or payload(b"new"))
            self.assertEqual(requested, [1, 2, 2, 3])
            self.assertEqual(result["pending"], 0)
            self.assertEqual(len(list(root.glob("*.fit"))), 3)

    def test_interruption_between_write_and_checkpoint_retries_same_id_idempotently(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            from cloud_acquisition import _save_reconcile
            saved = []
            def stop_after_write(directory, state):
                if saved:
                    raise SystemExit(15)
                saved.append(1)
                _save_reconcile(directory, state)
            with patch("cloud_acquisition._save_reconcile", side_effect=stop_after_write):
                with self.assertRaises(SystemExit):
                    reconcile(Client((1, 2)), root, lambda _: payload())
            existing, = root.glob("*.fit")
            before = existing.read_bytes()
            requested = []
            result = reconcile(Client(()), root, lambda aid: requested.append(aid) or payload())
            self.assertEqual(requested, [1, 2])
            self.assertEqual(result["written"], 1)
            self.assertEqual(existing.read_bytes(), before)
            self.assertEqual(result["pending"], 0)

    def test_soft_budget_returns_pending_after_first_download(self):
        with tempfile.TemporaryDirectory() as d:
            # First call sets deadline; second call (after first download) exceeds it.
            with patch("cloud_acquisition.time.monotonic", side_effect=(0, 121)):
                result = reconcile(Client((1, 2)), d, lambda _: payload())
            self.assertEqual(result["downloaded"], 1)
            self.assertEqual(result["pending"], 1)

    def test_corrupt_completed_artifact_cannot_qualify_sweep(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            reconcile(Client((1, 2)), root, lambda _: payload(), max_downloads=1)
            target, = root.glob("*.fit")
            target.write_bytes(fit(b"corrupted"))
            with self.assertRaisesRegex(ValueError, "reconciled artifact mismatch"):
                reconcile(Client(()), root, lambda _: payload(), max_downloads=1)
            self.assertTrue((root / ".cloud-reconcile.json").exists())

    def test_checkpoint_corruption_fails_closed_without_network_or_discard(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            reconcile(Client((1, 2)), root, lambda _: payload(), max_downloads=1)
            checkpoint = root / ".cloud-reconcile.json"
            state = json.loads(checkpoint.read_bytes())
            state["remaining"] = [1, 1]  # duplicate completed ID and duplicate pending
            data = json.dumps(state).encode()
            checkpoint.write_bytes(data)
            client = Client((3,))
            with self.assertRaisesRegex(ValueError, "invalid reconciliation checkpoint"):
                reconcile(client, root, lambda _: self.fail("unexpected download"))
            self.assertEqual(checkpoint.read_bytes(), data)
            self.assertEqual(client.calls, [])

    def test_unsafe_checkpoint_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            outside = root / "other"
            outside.write_bytes(b"private")
            outside.chmod(0o600)
            checkpoint = root / ".cloud-reconcile.json"
            checkpoint.symlink_to(outside)
            client = Client((3,))
            with self.assertRaises(OSError):
                reconcile(client, root, lambda _: self.fail("unexpected download"))
            self.assertEqual(outside.read_bytes(), b"private")
            self.assertEqual(client.calls, [])

    def test_page_cap_explicit_and_next_sweep_can_create_revision(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            args = {"page_size": 1, "max_pages": 2}
            result = reconcile(Client((1, 2, 3)), root, lambda _: payload(), **args)
            self.assertTrue(result["page_limit_reached"])
            self.assertFalse(result["download_limit_reached"])
            self.assertEqual(len(list(root.glob("*.fit"))), 2)
            result = reconcile(Client((1, 2, 3)), root, lambda _: payload(b"revised"), **args)
            self.assertEqual(result["written"], 2)
            self.assertEqual(len(list(root.glob("*.fit"))), 4)

class IsolatedReconciliationTests(unittest.TestCase):
    def test_rejected_id_retained_while_later_ids_progress(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            seen = []
            from test_cloud_acquisition import archive
            def download(aid):
                seen.append(aid)
                return archive(("bad.fit", b"x")) if aid == 2 else payload()
            r = reconcile(Client((1,2,3)), root, download, isolate_content_errors=True)
            self.assertEqual(seen, [1,2,3])
            self.assertEqual(r["pending"], 1)
            self.assertEqual(r["rejected"], 1)
            self.assertEqual(json.loads((root/".cloud-reconcile.json").read_text())["remaining"],[2])
            result = reconcile(Client(()), root, lambda aid: payload(), isolate_content_errors=True)
            self.assertEqual(result["pending"],0)
            self.assertEqual(len(list(root.glob("*.fit"))),3)
