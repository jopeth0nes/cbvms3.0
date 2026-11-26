"""Capacity-aware assessment cadence; retains one original localized frame.

Outcomes select a refresh interval only. No identities, embeddings or clothing
predictions are reused as evidence on another frame.
"""
import threading
import time


class AssessmentSchedule:
    def __init__(self, unresolved_interval=.25, confirmed_interval=.5, max_pending_age=.5):
        if not 0 < unresolved_interval <= confirmed_interval or max_pending_age <= 0:
            raise ValueError('Invalid assessment intervals')
        self.unresolved_interval = unresolved_interval
        self.confirmed_interval = confirmed_interval
        self.max_pending_age = max_pending_age
        self._lock = threading.RLock()
        self.reset()

    def reset(self):
        with self._lock:
            self._scope = None
            self._pending = None
            self._newest_at = float('-inf')
            self._last_sent_at = float('-inf')
            self._last_frame = None
            self._settled = set()

    @staticmethod
    def _scope_for(task):
        return (task.context.generation, task.camera_generation, task.context.frame_id[0],
                id(task.cancelled), task.uniform_enabled)

    def observe(self, result, *, observation_only=False, now=None):
        now = time.monotonic() if now is None else now
        task = result.task
        if not task.valid(now):
            return False
        with self._lock:
            scope = self._scope_for(task)
            if self._scope != scope:
                self.reset()
                self._scope = scope
            if task.context.captured_at <= self._newest_at:
                return False
            self._newest_at = task.context.captured_at
            self._pending = (task.for_observation_only(result.observations) if observation_only
                             else task.with_observations(result.observations))
            return True

    def completed(self, result):
        if result is None or not result.task.valid():
            return
        with self._lock:
            if self._scope_for(result.task) != self._scope or result.task.context.frame_id != self._last_frame:
                return
            self._settled = {(a.track_id, a.presence_id) for a in result.assessments[:64]
                if a.unknown_confirmed or (a.reliable_identity and a.state in
                    {'Uniform compliant', 'Suspected uniform violation'})}

    def dispatch(self, worker, *, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            task = self._pending
            if task is None:
                return False
            if not task.valid(now) or now-task.context.captured_at > self.max_pending_age:
                self._pending = None
                return False
            observations = task.observations or ()
            settled = not observations or all((o.track_id, o.presence_id) in self._settled for o in observations)
            interval = self.confirmed_interval if settled else self.unresolved_interval
            if task.context.captured_at-self._last_sent_at < interval-1e-6:
                return False
            if not worker.offer(task, only_if_idle=True):
                return False
            self._last_sent_at = task.context.captured_at
            self._last_frame = task.context.frame_id
            self._pending = None
            return True
