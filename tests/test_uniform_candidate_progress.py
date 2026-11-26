import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import uniform_candidate_worker as worker


class CandidateWorkerProgressTests(unittest.TestCase):
    def test_batch_progress_is_throttled_but_first_batch_is_immediate(self):
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            (run_dir / "status.json").write_text("{}", encoding="utf-8")
            times = iter((10.0, 10.1, 10.2, 10.59, 10.6))
            with patch.object(worker.time, "monotonic", side_effect=lambda: next(times)), \
                    patch.object(worker, "_utc", side_effect=[f"t{i}" for i in range(12)]):
                publisher = worker._ProgressPublisher(run_dir, 9.6, interval=0.5)
                first = publisher.publish(force=True, stage="training", current_epoch=1,
                                          batch_completed=0, batches_total=4)
                first_batch = publisher.publish(force=True, stage="training", current_epoch=1,
                                                batch_completed=1, batches_total=4)
                self.assertIsNotNone(first_batch)
                self.assertIsNone(publisher.publish(stage="training", batch_completed=2))
                self.assertIsNone(publisher.publish(stage="training", batch_completed=3))
                final_batch = publisher.publish(stage="training", batch_completed=4)

            self.assertEqual(first["batch_completed"], 0)
            self.assertEqual(first_batch["batch_completed"], 1)
            self.assertEqual(final_batch["batch_completed"], 4)
            self.assertEqual(final_batch["elapsed_seconds"], 1.0)
            persisted = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(persisted["progress_updated_at"], "t4")
            self.assertEqual(persisted["batch_completed"], 4)

    def test_worker_failure_persists_terminal_stage_and_elapsed_legacy_safely(self):
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            (run_dir / "status.json").write_text(json.dumps({
                "status": "running", "worker_started_at": "2026-11-15T00:00:00Z", "epoch": 2
            }), encoding="utf-8")
            with patch.object(worker.traceback, "print_exc"):
                result = worker.main([str(run_dir), "-1", "start"])
            self.assertEqual(result, 1)
            persisted = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(persisted["status"], "failed")
            self.assertEqual(persisted["stage"], "failed")
            self.assertEqual(persisted["epoch"], 2)
            self.assertGreaterEqual(persisted["elapsed_seconds"], 0)
            self.assertTrue(persisted["progress_updated_at"])

    def test_legacy_status_without_worker_start_time_keeps_safe_elapsed(self):
        self.assertEqual(worker._elapsed_from_status({"elapsed_seconds": 7.25}), 7.25)


if __name__ == "__main__":
    unittest.main()
