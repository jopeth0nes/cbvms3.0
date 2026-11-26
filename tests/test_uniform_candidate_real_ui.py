"""Opt-in real native candidate feedback verification; disposable inputs only."""
import hashlib
import json
import os
import shutil
import time
import unittest
from pathlib import Path

from tests import test_training_import_integrated_ui as integrated
from tests import test_training_import_minimum as minimum


class CandidateRealUITests(unittest.TestCase):
    setUp = integrated.IntegratedImportUITests.setUp
    tearDown = integrated.IntegratedImportUITests.tearDown
    open_view = integrated.IntegratedImportUITests.open_view
    pump = integrated.IntegratedImportUITests.pump
    wait = integrated.IntegratedImportUITests.wait
    descendants = integrated.IntegratedImportUITests.descendants
    def candidate_window(self):
        import customtkinter as ctk
        from ui.uniform_candidate_panel import TRAIN_ACTION
        self.wait(lambda: not self.view.task.busy)
        button = next(w for w in self.descendants(self.view)
                      if isinstance(w, ctk.CTkButton) and w.cget('text') == TRAIN_ACTION)
        button.invoke()
        self.wait(lambda: self.view._candidate_window is not None
                  and self.view._candidate_window.winfo_exists()
                  and not self.view.candidate_launch_pending)
        window = self.view._candidate_window
        self.wait(lambda: not window.task.busy)
        return window

    @unittest.skipUnless(os.environ.get('CBVMS_RUN_REAL_TRAINING_SMOKE') == '1', 'explicit real-training opt-in')
    def test_cpu_feedback_cancel_resume_reopen(self):
        evidence = Path('output/candidate-feedback/real-ui')
        evidence.mkdir(parents=True, exist_ok=True)
        protected = [Path('yolov8n-cls.pt'), Path('models/uniform_cls.pt'), Path('data/uniform_models/active.json')]
        hashes = lambda: {str(p): hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None for p in protected}
        before = hashes()
        fixture = minimum.TrainingImportMinimumTests()
        fixture.setUp()
        try:
            fixture.populate((6, 38, 7))
            self.view.destroy()
            self.dataset = fixture.dataset
            self.view = self.open_view()
            window = self.candidate_window()
            service = window.service
            observations = []
            def observe(view):
                original = view._loaded
                def loaded(result):
                    original(result)
                    observations.append(dict(view.current, animated=view._animated,
                        label=view.stage_label.cget('text'), display=view.message.cget('text')))
                view._loaded = loaded
            observe(window)
            window.ack.toggle()
            for name, value in [('epochs', '1'), ('batch', '2'), ('threads', '1')]:
                window.options[name].set(value)
            window.start_button.invoke()
            self.assertEqual(window.stage_label.cget('text'), 'Starting training…')
            self.assertTrue(window._animated)
            self.assertEqual(window.start_button.cget('state'), 'disabled')
            window.start_button.invoke()
            self.wait(lambda: window.selected_run_id is not None, timeout=30)
            run_id = window.selected_run_id
            self.assertEqual(window.run_id, run_id)
            self.assertEqual(len(service.list_runs()), 1)
            self.wait(lambda: window.current.get('batch_completed', 0) > 0 and window.current.get('epoch') == 0, timeout=90)
            self.assertEqual(window.current['device'], 'cpu')
            self.assertIn('Last progress:', window.message.cget('text'))
            window.cancel_button.invoke()
            self.wait(lambda: window.current.get('status') == 'cancelled' and not service.is_busy(), timeout=60)
            self.assertTrue(window.current['resumable'])
            cancelled = service.status(run_id)
            window.destroy()
            self.assertIsNone(window._poll)
            self.assertIsNone(window.task._poll_id)
            self.view.tabs._segmented_button._buttons_dict['Evaluation & Models'].invoke()
            window = self.candidate_window()
            observe(window)
            self.assertEqual(window.run_id, run_id)
            window.ack.toggle()
            window.resume_button.invoke()
            self.wait(lambda: window.current.get('status') in {'running','preparing'} and not window.task.busy, timeout=30)
            self.assertEqual(window.selected_run_id, run_id)
            window.destroy()
            window = self.candidate_window()
            observe(window)
            self.assertEqual(window.run_id, run_id)
            self.wait(lambda: window.current.get('status') in {'completed','failed'} and not service.is_busy(), timeout=180)
            final = service.status(run_id)
            run_dir = service.candidates_root / run_id
            for name in ('status.json','config.json','train.log','metrics.json','last_checkpoint.json','limitations.txt'):
                if (run_dir / name).exists():
                    shutil.copyfile(run_dir / name, evidence / name)
            (evidence / 'observations.json').write_text(json.dumps(dict(run_id=run_id, observations=observations,
                cancelled=cancelled, final=final, protected_before=before, protected_after=hashes()), indent=2))
            self.assertEqual(final['status'], 'completed', service.read_job_details(run_id, log=True))
            self.assertTrue((run_dir / 'candidate.pt').is_file())
            self.assertTrue((run_dir / 'metrics.json').is_file())
            self.assertEqual(window.progress.get(), 1)
            self.assertIn('Completed', window.result_banner.cget('text'))
            self.assertEqual(window.notification_count, 1)
            self.pump(1300)
            self.assertEqual(window.notification_count, 1)
            window.dismiss_feedback()
            self.wait(lambda: not window.details_task.busy and window.current.get('result_dismissed'))
            window.destroy()
            window = self.candidate_window()
            self.assertEqual(window.run_id, run_id)
            self.assertEqual(window.result_banner.cget('text'), '')
            self.assertEqual(window.notification_count, 0)
            self.assertTrue(any(o['animated'] and o.get('stage') == 'loading_model' for o in observations))
            self.assertTrue(any(o.get('batch_completed', 0) > 0 and o.get('epoch') == 0 for o in observations))
            window.destroy()
            self.assertIsNone(window._poll)
            self.assertIsNone(window.details_task._poll_id)
            self.assertEqual(hashes(), before)
        finally:
            if 'service' in locals() and service.is_busy():
                service.cancel(service.status()['run_id'])
                self.wait(lambda: not service.is_busy(), timeout=60)
            fixture.doCleanups()
