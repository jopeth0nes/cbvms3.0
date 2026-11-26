"""Freshness/capacity/evidence regressions for the normal adaptive live route."""
from dataclasses import replace
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import patch

from core.assessment_schedule import AssessmentSchedule
from core.live_pipeline import LiveWorker, MonitorResult, TrackedFace
from core.live_state import FrameContext
from tests.test_live_pipeline import PipelineFixture
from tests.test_live_dashboard import dashboard
from ui.dashboard import CBVMSDashboard, capture_status_text


class Worker:
    def __init__(self):
        self.busy = False
        self.tasks = []
    def offer(self, task, *, only_if_idle=False):
        assert only_if_idle
        if self.busy:
            return False
        self.tasks.append(task)
        self.busy = True
        return True


class AssessmentScheduleTests(unittest.TestCase):
    def setUp(self):
        self.fx = PipelineFixture()
        self.schedule = AssessmentSchedule()
        self.worker = Worker()

    def localized(self, seq, at=None, presence='p1', **changes):
        task = self.fx.task(seq, **changes)
        if at is not None:
            task = replace(task, context=FrameContext(task.context.generation, task.context.frame_id, at))
        obs = TrackedFace((80,20,130,90),.99,(),1,presence,0,(50,0,160,300),(65,100,145,210))
        return MonitorResult(task, (), task.context.captured_at+.01, observations=(obs,))

    def dispatch(self, result):
        now = result.task.context.captured_at+.02
        self.schedule.observe(result, now=now)
        return self.schedule.dispatch(self.worker, now=now)

    def test_busy_worker_keeps_only_freshest_original_owned_frame(self):
        self.assertTrue(self.dispatch(self.localized(1, at=10)))
        for i in range(2,20):
            self.assertFalse(self.dispatch(self.localized(i, at=10+i*.04)))
        self.assertEqual(len(self.worker.tasks),1)
        self.worker.busy = False
        self.assertTrue(self.schedule.dispatch(self.worker, now=10.79))
        sent = self.worker.tasks[-1]
        self.assertEqual(sent.context.frame_id[1],19)
        self.assertFalse(sent.frame.flags.writeable)
        self.assertIsNone(self.schedule._pending)

    def test_stale_cancelled_duplicate_and_reset_do_not_dispatch(self):
        local = self.localized(1,at=10)
        self.schedule.observe(local,now=10.1)
        self.assertFalse(self.schedule.observe(local,now=10.2))
        self.assertFalse(self.schedule.dispatch(self.worker,now=10.6))
        self.assertIsNone(self.schedule._pending)
        self.schedule.observe(self.localized(2,at=11),now=11.1)
        self.fx.cancelled.set()
        self.assertFalse(self.schedule.dispatch(self.worker,now=11.2))
        self.schedule.reset()
        self.assertIsNone(self.schedule._pending)
        self.assertFalse(self.schedule._settled)

    def test_250ms_unresolved_then_500ms_confirmed_without_reusing_evidence(self):
        local = self.localized(1,at=10)
        self.assertTrue(self.dispatch(local))
        completed = self.fx.analyze(1)
        completed = replace(completed, task=self.worker.tasks[-1], assessments=(replace(completed.assessments[0],
            reliable_identity=True, state='Uniform compliant', track_id=1,presence_id='p1'),))
        with patch('core.live_pipeline.time.monotonic',return_value=10.1):
            self.schedule.completed(completed)
        self.worker.busy=False
        self.assertFalse(self.dispatch(self.localized(2,at=10.25)))
        self.assertTrue(self.dispatch(self.localized(3,at=10.5)))
        # A different tracked passage receives fast confirmation opportunities.
        self.worker.busy=False
        self.assertTrue(self.dispatch(self.localized(4,at=10.75,presence='new-person')))
        self.assertFalse(self.worker.tasks[-1].observations[0].presence_id=='p1')

    def test_camera_or_session_change_resets_cadence(self):
        self.assertTrue(self.dispatch(self.localized(1,at=10)))
        self.worker.busy=False
        self.assertTrue(self.dispatch(self.localized(2,at=10.1,camera_generation=99)))
        self.schedule.reset()
        with patch('core.live_pipeline.time.monotonic',return_value=10.2):
            self.schedule.completed(MonitorResult(self.worker.tasks[-1],(),10.2))
        self.assertFalse(self.schedule._settled)

    def test_actual_pipeline_keeps_four_fresh_observation_requirement(self):
        def passage(gap):
            fx=PipelineFixture();schedule=AssessmentSchedule();worker=Worker();results=[]
            for seq in range(1,5):
                local=self.localized(seq,at=100+(seq-1)*gap)
                schedule.observe(local,now=local.task.context.captured_at+.01)
                self.assertTrue(schedule.dispatch(worker,now=local.task.context.captured_at+.01))
                with patch('core.live_pipeline.time.monotonic',return_value=local.task.context.captured_at+.05), \
                     patch('core.live_pipeline.skin_fraction',return_value=0.):
                    outcome=fx.processor.analyze(worker.tasks[-1]); schedule.completed(outcome)
                results.append(outcome)
                worker.busy=False
            self.assertFalse(any(a.accepted_categories for r in results[:3] for a in r.assessments))
            self.assertEqual(results[-1].assessments[0].accepted_categories,('wrong_uniform',))
            # Classification and identity still run on every assessed fresh frame.
            self.assertEqual(fx.recognizer.recognize_faces.call_count,4)
            fx.database.log_violation.assert_not_called()
            return results[-1].task.context.captured_at-results[0].task.context.captured_at
        self.assertAlmostEqual(passage(.5),1.5)
        self.assertAlmostEqual(passage(.25),.75)

    def test_dashboard_uses_capacity_aware_route_without_tk(self):
        panel=dashboard()
        panel._assessment_schedule=self.schedule
        panel._live_worker=self.worker
        panel._monitor_generation=1;panel._camera_generation=0
        local=self.localized(1,at=10)
        with patch('core.live_pipeline.time.monotonic',return_value=10.1), \
             patch('core.assessment_schedule.time.monotonic',return_value=10.1):
            CBVMSDashboard._on_localized(panel,local)
        self.assertEqual(len(self.worker.tasks),1)
        self.assertIs(self.worker.tasks[0].frame,local.task.frame)
        self.assertEqual(self.worker.tasks[0].observations,local.observations)

    def test_fps_status_distinguishes_settings_and_delivery(self):
        text=capture_status_text(dict(requested_fps=60,negotiated_fps=30,capture_fps=20))
        self.assertIn('Capture 20.0',text)
        self.assertIn('Requested 60.0',text)
        self.assertIn('Reported 30.0',text)
        self.assertIn('—',capture_status_text({}))

    def test_real_worker_refuses_duplicate_launch_when_busy_and_notifies_result_once(self):
        gate=threading.Event();started=threading.Event();received=[]
        def analyze(task):
            started.set();gate.wait(2)
            return MonitorResult(task,(),time.monotonic())
        processor=SimpleNamespace(analyze=analyze,persist=lambda r:None)
        worker=LiveWorker(processor,observation_only=True)
        worker.on_result=received.append
        worker.start()
        try:
            local=self.localized(1)
            # Use actual fresh wall-clock task timestamps for the real worker.
            task=replace(local.task,context=FrameContext(1,('test',1),time.monotonic()))
            self.assertTrue(worker.offer(task,only_if_idle=True))
            self.assertTrue(started.wait(1))
            self.assertFalse(worker.offer(task,only_if_idle=True))
            self.assertEqual(worker.requests.qsize(),0)
            gate.set()
            deadline=time.monotonic()+2
            while not received and time.monotonic()<deadline:time.sleep(.01)
            self.assertEqual(len(received),1)
        finally:
            gate.set();worker.stop();self.assertTrue(worker.done.wait(2))

    def test_stop_racing_idle_offer_cannot_leave_orphaned_request(self):
        entered=threading.Event();release=threading.Event()
        class Gate:
            def __enter__(self):
                entered.set();release.wait(2)
            def __exit__(self,*args):pass
        worker=LiveWorker(SimpleNamespace(),observation_only=True)
        worker._dispatch_lock=Gate()
        accepted=[]
        task=self.localized(1).task
        thread=threading.Thread(target=lambda:accepted.append(worker.offer(task,only_if_idle=True)))
        thread.start()
        self.assertTrue(entered.wait(1))
        worker.stop_event.set();release.set();thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(accepted,[False])
        self.assertTrue(worker.requests.empty())
