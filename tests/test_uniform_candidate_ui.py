"""Native candidate workflow with disposable state; no model or camera jobs."""
import tempfile
import threading
import time
from pathlib import Path
import unittest
from unittest.mock import Mock

from ui.uniform_candidate_panel import CandidateTrainingWindow
from ui.window_lifecycle import WorkspaceWindow


class CandidateUITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = WorkspaceWindow()
        self.errors = []
        self.root.report_callback_exception = lambda *a: self.errors.append(a)
        self.service = Mock()
        self.service.summary.return_value = dict(included_by_category={'campus_uniform': 0,
            'organizational_shirt': 0, 'other_clothing': 0}, groups_by_category={}, pending=963,
            excluded=0, quality_blocked=0, eligible=False, reasons=['Campus Uniform needs reviewed examples.'])
        self.service.status.return_value = dict(run_id=None, status='idle', epoch=0, epochs=0,
                                                message='No candidate job exists.', resumable=False)
        self.service.resume.side_effect = lambda run_id: run_id
        self.service.is_busy.return_value = False
        self.service.list_runs.return_value = []
        self.busy = False
        self.view = CandidateTrainingWindow(self.root, self.service, self.tmp.name,
                                             training_busy=lambda: self.busy)
        self.wait()

    def tearDown(self):
        self.root.destroy()
        self.tmp.cleanup()
        self.assertEqual(self.errors, [])

    def pump(self, ms=40):
        self.root.after(ms, self.root.quit)
        self.root.mainloop()

    def wait(self):
        end = time.monotonic() + 5
        while self.view.task.busy and time.monotonic() < end:
            self.pump()
        self.assertFalse(self.view.task.busy)

    def eligible(self):
        self.service.summary.return_value.update(eligible=True, reasons=[],
            included_by_category={c:5 for c in ('campus_uniform','organizational_shirt','other_clothing')})
        self.view.refresh()
        self.wait()
        self.view.ack.select()
        self.view._buttons()

    def test_missing_training_ready_examples_block_and_show_counts(self):
        self.assertIn('Pending: 963', self.view.coverage.cget('text'))
        self.assertIn('Training blocked', self.view.readiness.cget('text'))
        self.view.ack.select()
        self.view.start()
        self.service.start.assert_not_called()
        self.assertEqual(self.view.start_button.cget('state'), 'disabled')

    def test_start_off_tk_with_resource_ack_and_bounded_config(self):
        main = threading.get_ident()
        threads = []
        self.service.start.side_effect = lambda config: threads.append(threading.get_ident()) or 'a'*32
        self.eligible()
        self.view.ack.deselect()
        self.view.start()
        self.service.start.assert_not_called()
        self.view.ack.select()
        self.view.start()
        self.wait()
        self.service.start.assert_called_once_with(dict(epochs=5,batch=4,threads=2,min_per_class=5,synthetic_smoke=False,allow_accelerator=False))
        self.assertNotIn(main, threads)

    def test_other_training_blocks_start_and_resume(self):
        self.eligible()
        self.busy = True
        self.view.start()
        self.view.current.update(resumable=True)
        self.view.resume()
        self.service.start.assert_not_called()
        self.service.resume.assert_not_called()

    def test_cancel_progress_and_recover_resume(self):
        state = dict(run_id='a'*32,status='running',epoch=1,epochs=5,message='Epoch complete.',resumable=True)
        self.service.status.return_value = state
        self.view.refresh(); self.wait()
        self.assertEqual(self.view.cancel_button.cget('state'), 'normal')
        self.assertAlmostEqual(self.view.progress.get(), .2)
        self.view.cancel(); self.wait()
        self.service.cancel.assert_called_once_with('a'*32)
        state.update(status='cancelled')
        self.view.refresh(); self.wait()
        self.view.ack.select()
        self.view.resume(); self.wait()
        self.service.resume.assert_called_once_with('a'*32)
        self.assertIn(str(Path(self.tmp.name)/('a'*32)), self.view.artifact.cget('text'))

    def test_terminal_status_waits_for_worker_lock_release(self):
        self.eligible()
        self.service.status.return_value = dict(run_id='a'*32,status='cancelled',epoch=1,epochs=5,resumable=True)
        self.service.is_busy.return_value = True
        self.view.refresh(); self.wait()
        self.assertEqual(self.view.start_button.cget('state'), 'disabled')
        self.assertEqual(self.view.resume_button.cget('state'), 'disabled')
        self.service.is_busy.return_value = False
        self.view.refresh(); self.wait()
        self.assertEqual(self.view.resume_button.cget('state'), 'normal')

    def test_recover_selected_older_candidate(self):
        old = dict(run_id='b'*32,status='cancelled',epoch=1,epochs=5,message='Cancelled.',resumable=True)
        self.service.list_runs.return_value = [old]
        self.service.status.side_effect = lambda run_id=None: old if run_id else dict(run_id='a'*32,status='completed',epoch=5,epochs=5,resumable=False)
        self.view.refresh(); self.wait()
        self.view.select_run('b'*32 + ' • cancelled'); self.wait()
        self.view.ack.select()
        self.view.resume(); self.wait()
        self.service.resume.assert_called_once_with('b'*32)

    def test_failure_report_and_close_during_operation(self):
        self.eligible()
        self.service.start.side_effect = ValueError('Frozen input hash mismatch')
        self.view.start(); self.wait()
        self.assertIn('Frozen input hash mismatch', self.view.message.cget('text'))
        gate = threading.Event()
        done = threading.Event()
        self.service.start.side_effect = lambda _: (gate.wait(2), done.set())
        self.view.start()
        self.view.destroy()
        gate.set()
        self.assertTrue(done.wait(2))
        self.pump(100)
        self.service.cancel.assert_not_called()

    def test_rejected_start_error_survives_poll_and_reopen(self):
        self.eligible()
        self.service.start.side_effect = ValueError('Cannot create candidate folder: permission denied')
        self.view.start_button.invoke(); self.wait()
        self.view.refresh(); self.wait()
        self.assertIn('permission denied', self.view.error_label.cget('text'))
        self.view.destroy()
        self.view = CandidateTrainingWindow(self.root, self.service, self.tmp.name)
        self.wait()
        self.assertIn('permission denied', self.view.error_label.cget('text'))
        self.view.dismiss_feedback()
        self.assertEqual(self.view.error_label.cget('text'), '')

    def test_one_click_acknowledges_start_and_binds_returned_job(self):
        self.eligible()
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.service.start.side_effect = lambda config: gate.wait(3) and 'd'*32
        self.view.start_button.invoke()
        self.assertIn('Starting training', self.view.stage_label.cget('text'))
        self.assertTrue(self.view.progress._loop_running)
        self.view.start_button.invoke()
        self.view.start()
        gate.set(); self.wait()
        self.service.start.assert_called_once()
        self.assertEqual(self.view.selected_run_id, 'd'*32)
        self.service.status.assert_called_with('d'*32)

    def test_terminal_banner_once_and_legacy_early_completion(self):
        state = dict(run_id='e'*32, status='completed', epoch=2, epochs=5,
                     message='Early stopping; candidate saved.', resumable=False)
        self.service.status.return_value = state
        self.view.refresh(); self.wait()
        self.assertEqual(self.view.progress.get(), 1)
        self.assertIn('Completed', self.view.result_banner.cget('text'))
        for _ in range(3):
            self.view.refresh(); self.wait()
        self.assertEqual(self.view.notification_count, 1)
        state['result_dismissed'] = True
        self.view.refresh(); self.wait()
        self.assertEqual(self.view.result_banner.cget('text'), '')

    def test_batch_progress_and_stale_are_not_terminal(self):
        self.service.status.return_value = dict(run_id='f'*32, status='running', stage='training',
            epoch=0, current_epoch=1, epochs=2, batch_completed=2, batches_total=4,
            device='cpu', elapsed_seconds=12, progress_stale=True)
        self.view.refresh(); self.wait()
        self.assertAlmostEqual(self.view.progress.get(), .25)
        self.assertIn('Batch 2/4', self.view.message.cget('text'))
        self.assertIn('stale', self.view.message.cget('text'))
        self.assertEqual(self.view.result_banner.cget('text'), '')
        self.assertEqual(self.view.current['epoch'], 0)

    def test_stage_animation_and_persistent_failure_results(self):
        for stage in ('preparing', 'loading_model', 'validating', 'saving'):
            self.service.status.return_value = dict(run_id='a'*32, status='running', stage=stage,
                epoch=0, epochs=1, message=stage)
            self.view.refresh(); self.wait()
            self.assertTrue(self.view.progress._loop_running)
            self.assertTrue(self.view._animated)
        for state in ('failed', 'interrupted', 'cancelled'):
            self.service.status.return_value = dict(run_id='a'*32, status=state, epoch=0, epochs=1,
                message='Specific reason; inspect training log', elapsed_seconds=2)
            self.view.refresh(); self.wait()
            self.assertFalse(self.view.progress._loop_running)
            self.assertIn(state.title(), self.view.result_banner.cget('text'))
            self.view.refresh(); self.wait()
            self.assertIn('Specific reason', self.view.result_banner.cget('text'))
        self.view.destroy()
        self.assertIsNone(self.view._poll)
        self.assertIsNone(self.view.task._poll_id)
        self.assertIsNone(self.view.details_task._poll_id)
