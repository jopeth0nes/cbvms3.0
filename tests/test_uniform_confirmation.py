"""Occlusion/recovery regressions using default timing and disposable SQLite."""
from pathlib import Path
import tempfile
import unittest

from core.live_state import LiveConfig, LiveState, CHECKING_UNIFORM, UNIFORM_COMPLIANT
from core.detection_audio import select_sound, SoundKind
from database.db_manager import CBVMSDatabase
from tests.test_live_state import row, update
from tests.test_live_pipeline import PipelineFixture


class UniformConfirmationTests(unittest.TestCase):
    def sequence(self, labels, **changes):
        state = LiveState()
        return [update(state, i, [row(uniform=label, **changes)])[0]
                for i, label in enumerate(labels, 1)]

    def test_brief_wrong_then_clear_compliance_never_accepts(self):
        results = self.sequence(['correct_uniform'] * 4 + ['wrong_uniform'] * 3
                                + ['correct_uniform'] * 4)
        self.assertFalse(any(a.accepted_categories for a in results))
        self.assertEqual(results[-1].state, UNIFORM_COMPLIANT)

    def test_alternating_predictions_never_accumulate_a_violation(self):
        results = self.sequence(['correct_uniform', 'wrong_uniform'] * 20)
        self.assertFalse(any(a.accepted_categories for a in results))

    def test_sustained_wrong_waits_for_grace_and_current_supporting_frame(self):
        results = self.sequence(['wrong_uniform'] * 11)
        # Identity settles at .50s, third wrong at 1.00s; grace ends at 2.50s.
        self.assertFalse(any(a.accepted_categories for a in results[:9]))
        self.assertEqual(results[3].state, CHECKING_UNIFORM)
        self.assertEqual(results[9].accepted_categories, ('wrong_uniform',))
        self.assertEqual(results[10].accepted_categories, ('wrong_uniform',))

    def test_fast_frames_cannot_shorten_grace(self):
        state = LiveState()
        for i in range(1, 101):
            a = update(state, i, [row(uniform='wrong_uniform')], at=i*.01)[0]
            self.assertFalse(a.accepted_categories)

    def test_pending_result_cannot_play_violation_audio(self):
        results = self.sequence(['wrong_uniform'] * 10)
        self.assertTrue(all(select_sound(a, False) != SoundKind.VIOLATION for a in results[:9]))
        self.assertEqual(select_sound(results[-1], False), SoundKind.VIOLATION)

    def test_single_correct_frame_is_not_compliance_and_wrong_must_requalify(self):
        results = self.sequence(['wrong_uniform'] * 8 + ['correct_uniform'] + ['wrong_uniform'] * 9)
        self.assertEqual(results[8].state, CHECKING_UNIFORM)
        self.assertFalse(any(a.accepted_categories for a in results[:-1]))
        self.assertEqual(results[-1].accepted_categories, ('wrong_uniform',))

    def test_two_students_and_changed_identity_never_share_pending_time(self):
        state = LiveState()
        for i in range(1, 11):
            a, b = update(state, i, [row('A', uniform='wrong_uniform'),
                                      row('B', x=350, appearance=1)])[0:2]
        self.assertEqual(a.accepted_categories, ('wrong_uniform',))
        self.assertEqual(b.state, UNIFORM_COMPLIANT)
        for i in range(11, 18):
            a = update(state, i, [row('C', uniform='wrong_uniform')])[0]
            self.assertFalse(a.accepted_categories)

    def test_invalid_timing_configuration_is_rejected(self):
        for changes in ({'uniform_grace_seconds': -1}, {'uniform_grace_seconds': float('nan')},
                        {'uniform_max_sample_gap': 0}, {'uniform_max_sample_gap': float('inf')}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                LiveConfig(**changes)

    def test_uncertainty_and_missing_torso_break_pending_evidence(self):
        for change in ({'uniform_label': None}, {'uniform_conf': .1},
                       {'torso_valid': False}, {'uniform_available': False}):
            with self.subTest(change=change):
                state = LiveState()
                for i in range(1, 9):
                    update(state, i, [row(uniform='wrong_uniform')])
                update(state, 9, [row(uniform='wrong_uniform', **change)])
                for i in range(10, 17):
                    a = update(state, i, [row(uniform='wrong_uniform')])[0]
                    self.assertFalse(a.accepted_categories)

    def test_missing_person_model_change_and_session_switch_cancel_candidate(self):
        for reset in ('missing', 'model', 'session'):
            with self.subTest(reset=reset):
                state = LiveState()
                for i in range(1, 9):
                    update(state, i, [row(uniform='wrong_uniform')])
                if reset == 'missing':
                    update(state, 9, [])
                elif reset == 'model':
                    state.clear_uniform_evidence()
                for i in range(10, 17):
                    a = update(state, i, [row(uniform='wrong_uniform')],
                               generation=2 if reset == 'session' else 1)[0]
                    self.assertFalse(a.accepted_categories)

    def test_unobserved_time_cannot_finish_grace(self):
        state = LiveState()
        for i in range(1, 9):
            update(state, i, [row(uniform='wrong_uniform')])
        a = update(state, 9, [row(uniform='wrong_uniform')], at=4.)[0]
        self.assertFalse(a.accepted_categories)

    def test_recovery_and_sustained_wrong_persist_only_the_confirmed_incident(self):
        with tempfile.TemporaryDirectory() as temporary:
            db = CBVMSDatabase(Path(temporary) / 'test.db')
            db.initialize(process_deadlines=False)
            db.insert_student('S-1', 'Synthetic', 'BSIT', '3A', b'', b'')
            fx = PipelineFixture(uniform_grace_seconds=LiveConfig().uniform_grace_seconds)
            fx.processor.database = db
            labels = ['correct_uniform'] * 4 + ['wrong_uniform'] * 3 + ['correct_uniform'] * 4
            for i, label in enumerate(labels, 1):
                fx.trainer.predict_proba.return_value = {'correct_uniform': .9 if label == 'correct_uniform' else .1}
                result = fx.analyze(i)
                fx.persist(result)
            with db.connect() as conn:
                for table in ('violations', 'student_notifications', 'strikes'):
                    self.assertEqual(conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)
            fx.notifier.notify.assert_not_called()
            self.assertEqual(fx.processor.cooldowns, {})
            fx.trainer.predict_proba.return_value = {'correct_uniform': .1}
            for i in range(12, 26):
                fx.persist(fx.analyze(i))
            with db.connect() as conn:
                incidents = conn.execute('SELECT * FROM violations').fetchall()
                self.assertEqual(len(incidents), 1)
                self.assertEqual(incidents[0]['status'], 'pending_review')
                self.assertEqual(incidents[0]['student_id'], 'S-1')
                self.assertEqual(conn.execute('SELECT count(*) FROM student_notifications').fetchone()[0], 1)
            fx.notifier.notify.assert_called_once()
