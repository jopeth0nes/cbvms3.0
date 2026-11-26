"""Opt-in real models on a public repeated still; no walking/accuracy claim."""
import json
import os
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from core.assessment_schedule import AssessmentSchedule
from core.live_pipeline import FaceTrackingProcessor, LiveProcessor, LiveWorker, MonitorTask
from core.live_state import FrameContext
from core.monitor_models import MonitorModels
from core.recognizer import FaceRecognizer
from core.person_detector import PersonDetector
from core.performance import PERF
from scripts.probe_monitor_camera import ProbeRoster
from ui.dashboard import CBVMSDashboard


class RealAssessmentPipelineTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('CBVMS_REAL_ASSESSMENT_SMOKE') == '1', 'explicit real-model opt-in')
    def test_public_still_identity_torso_uniform_and_adaptive_startup(self):
        cv2.setNumThreads(2)
        PERF.enabled=True
        roster=ProbeRoster()
        recognizer=FaceRecognizer(roster);detector=PersonDetector(backend='cpu')
        models=MonitorModels(recognizer,detector);models.start();models.wait(60)
        self.assertTrue(all(models.readiness.ready(k) for k in ('face','recognition','body','uniform')))
        image=cv2.imread('.venv/lib/python3.12/site-packages/ultralytics/assets/zidane.jpg')
        self.assertIsNotNone(image)
        # Isolate one person for the positive pipeline check. The unmodified
        # two-person still correctly abstains because its torsos overlap.
        image=image[:, :730].copy()
        faces=recognizer.detect_faces(image)
        self.assertTrue(faces)
        embedding=recognizer._embed_detections(image,faces)[0][1]
        # A public-still pseudonym, in memory only. Same-image enrollment is NOT an accuracy evaluation.
        with recognizer._lock:
            recognizer._known=[(dict(roster.student),np.asarray([embedding],np.float32))]
        outcomes={}
        try:
            for policy in ('legacy','adaptive'):
                cancel=threading.Event()
                processor=LiveProcessor(roster,recognizer,detector,models.trainer,models.uniform_matcher,None,
                    observation_only=True)
                processor.readiness=models.readiness
                worker=LiveWorker(processor,observation_only=True)
                schedule=AssessmentSchedule() if policy=='adaptive' else None
                owner=SimpleNamespace(_observation_only=True,_candidate_router=None,
                    _readiness=models.readiness,_monitor_generation=1,_camera_generation=0,
                    _monitor_offer_time=-1e9,_live_worker=worker,_assessment_schedule=schedule)
                received=[]
                uniform_before=PERF.snapshot().get('uniform_inference',{}).get('count',0)
                origin=time.monotonic()
                def record(result):
                    if schedule:schedule.completed(result)
                    received.append({'seconds':time.monotonic()-origin,
                        'states':[a.state for a in result.assessments],
                        'reliable':any(a.reliable_identity for a in result.assessments),
                        'assessed':any(a.uniform_label for a in result.assessments),
                        'reasons':[a.reason for a in result.assessments]})
                worker.on_result=record
                if schedule:worker.on_idle=lambda:schedule.dispatch(worker)
                tracker=FaceTrackingProcessor(recognizer,detector,models.readiness,
                    lambda result:CBVMSDashboard._on_localized(owner,result))
                worker.start();seq=0
                try:
                    while time.monotonic()-origin<4:
                        seq+=1
                        task=MonitorTask(FrameContext(1,('public-still',seq),time.monotonic()),
                            image,time.time(),cancel,observation_only=True)
                        tracker.analyze(task)
                        time.sleep(.03)
                finally:
                    cancel.set();worker.stop();self.assertTrue(worker.done.wait(10))
                    if schedule:schedule.reset()
                outcomes[policy]={'observations':received,'first_identity_seconds':next((r['seconds'] for r in received if r['reliable']),None),
                    'first_uniform_seconds':next((r['seconds'] for r in received if r['assessed']),None),
                    'worker_error':worker.last_error,
                    'uniform_calls':PERF.snapshot().get('uniform_inference',{}).get('count',0)-uniform_before}
            report=dict(kind='public repeated still; same-image temporary identity; NOT walking or independent accuracy',
                outcomes=outcomes,business_writes=0,images_saved=0,embeddings_saved=0,timings=PERF.snapshot())
            Path('output/live-assessment-improvements/real-public-pipeline.json').write_text(json.dumps(report,indent=2)+'\n')
            for policy in outcomes:
                self.assertFalse(outcomes[policy]['worker_error'])
                self.assertIsNotNone(outcomes[policy]['first_identity_seconds'],outcomes)
                # A suit jacket has no garment ground truth and may correctly
                # abstain. Verify the real classifier ran; never lower its gates.
                self.assertGreater(outcomes[policy]['uniform_calls'],0,outcomes)
        finally:
            with recognizer._lock:recognizer._known=[]
            models.cancel_pending();models.wait(5)
