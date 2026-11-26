"""Disposable service status/error recovery and persistent UI outcome tests."""
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.uniform_candidate import CandidateService, _TrainingLock
from tests import test_uniform_candidate as candidate_tests


class CandidateFeedbackTests(unittest.TestCase):
    def test_preparation_and_launch_errors_survive_polling(self):
        for boundary in ('_freeze', '_spawn'):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as temporary:
                _, service, _ = candidate_tests.CandidateFreezeTests().make_fixture(Path(temporary))
                with patch.object(service, boundary, side_effect=RuntimeError('injected ' + boundary)):
                    run_id = service.start({'epochs': 1, 'min_per_class': 2, 'synthetic_smoke': True})
                    deadline = time.monotonic() + 10
                    while service.is_busy() and time.monotonic() < deadline:
                        time.sleep(.01)
                for _ in range(2):
                    state = service.status(run_id)
                    self.assertEqual(state['status'], 'failed')
                    self.assertIn('injected ' + boundary, state['message'])
                    self.assertEqual(state['stage'], 'failed')

    def test_actual_child_exit_is_never_completion(self):
        with tempfile.TemporaryDirectory() as temporary:
            _, service, _ = candidate_tests.CandidateFreezeTests().make_fixture(Path(temporary))
            for code in (0, 7):
                run_id = str(code) * 32
                folder = service.candidates_root / run_id
                folder.mkdir()
                service._status_write(folder, dict(run_id=run_id, status='running', epoch=0, epochs=1))
                child = subprocess.Popen([sys.executable, '-c', f'raise SystemExit({code})'])
                service._wait_worker(run_id, child)
                state = service.status(run_id)
                self.assertEqual(state['status'], 'failed' if code else 'interrupted')
                self.assertIn(f'code {code}', state['message'])

    def test_legacy_outcome_dismissal_and_bounded_details(self):
        with tempfile.TemporaryDirectory() as temporary:
            dataset, service, _ = candidate_tests.CandidateFreezeTests().make_fixture(Path(temporary))
            run_id = 'a' * 32
            folder = service.candidates_root / run_id
            folder.mkdir()
            service._status_write(folder, dict(run_id=run_id, status='completed', epoch=2, epochs=10,
                started_at='2026-11-15T00:00:00Z', message='Legacy completed'))
            original = (folder / 'status.json').read_bytes()
            state = service.status(run_id)
            self.assertEqual(state['stage'], 'completed')
            service.dismiss_result(run_id, state['outcome_key'])
            reopened = CandidateService(dataset, service.candidates_root, service.base_weights)
            self.assertTrue(reopened.status(run_id)['result_dismissed'])
            self.assertEqual((folder / 'status.json').read_bytes(), original)
            (folder / 'train.log').write_text('x' * 100000 + 'tail')
            details = reopened.read_job_details(run_id, log=True)
            self.assertIn('Last 64 KiB', details)
            self.assertTrue(details.endswith('tail'))
            self.assertLess(len(details), 66000)

    def test_staleness_requires_lock_evidence_for_interruption(self):
        with tempfile.TemporaryDirectory() as temporary:
            _, service, _ = candidate_tests.CandidateFreezeTests().make_fixture(Path(temporary))
            run_id = 'b' * 32
            folder = service.candidates_root / run_id
            folder.mkdir()
            service._status_write(folder, dict(run_id=run_id, status='running', epoch=0, epochs=1,
                progress_updated_at='2000-01-01T00:00:00Z'))
            lock = _TrainingLock(service.candidates_root)
            self.assertTrue(lock.acquire())
            try:
                state = service.status(run_id)
                self.assertTrue(state['progress_stale'])
                self.assertEqual(state['status'], 'running')
            finally:
                lock.release()
            self.assertEqual(service.status(run_id)['status'], 'interrupted')
