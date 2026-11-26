# Uniform obstruction and confirmation fix — 20 November 2026

The live monitor previously accepted three wrong predictions among five qualifying
observations, including alternating correct/wrong results. A later compliant
assessment did not retract the already published incident.

## Current behavior

- Three consecutive qualifying wrong observations start a provisional candidate.
  It remains **Checking uniform** for another 1.5 seconds, measured using capture
  timestamps. Only a fresh supporting observation after that period can accept it.
- A clear correct observation breaks the wrong sequence; three consecutive clear
  correct observations establish **Uniform compliant**. Uncertain predictions,
  invalid/obscured torsos and missing ownership also discard pending evidence.
- Gaps greater than 1 second between qualifying observations reset confirmation.
  Missing time never completes a verdict on its own. Camera/session, identity,
  ownership and model changes retain their existing evidence reset behavior.
- Nothing is persisted or announced as a uniform violation during confirmation.
  Accepted incidents retain the existing `pending_review` workflow, original-frame
  evidence, freshness checks and 300-second cooldown. Existing incidents are not
  automatically deleted or dismissed.
- The skin-color guard now checks both the complete torso crop and its central
  interior (middle 60% of width, lower 75% of height), using the existing 50%
  threshold. A central hand can therefore cause abstention even when surrounding
  fabric keeps the full-crop ratio low. No additional model inference was added;
  the check runs in the existing analysis worker.

This is a color heuristic, not semantic hand/object segmentation. It cannot
guarantee detection of every hand, bag, book, lighting condition or skin tone.
Skin-colored fabric may also cause abstention. The timing and interior region need
labeled physical trials before claiming camera accuracy or missed-violation rates.
Sustained wrong-uniform decisions now take longer, and short passages may remain
unassessed rather than generate an insufficiently supported incident.

## Verification

Before the fix, all eight initial regression cases failed (13 assertions including
subcases). A disposable SQLite trial reproduced the brief-wrong/recovered-correct
incident. After the fix, that sequence creates no incident, student notification or
strike; sustained wrong evidence creates exactly one pending-review incident and
one student notification. Synthetic central-hand images held for 20 observations
never reach classification or incident persistence. No live records were used.

```sh
PYTHONPATH=tests:. .venv/bin/python -B -m unittest tests.test_uniform_confirmation tests.test_torso_region tests.test_live_state tests.test_live_pipeline tests.test_coordinated_monitor tests.test_assessment_schedule tests.test_live_persistence tests.test_uniform_without_term tests.test_camera_switching tests.test_detection_audio tests.test_assessment_real_pipeline tests.test_student_management tests.test_uniform_models_integration -q
```

Result: 196 tests run, 195 passed, one opt-in real-model test skipped.
`git diff --check` passed. Existing routing/persistence fixtures explicitly set
zero grace to isolate those responsibilities; the new confirmation regressions
exercise production timing, including persistence and audio selection.

A broader run also found the existing attendance test
`test_two_known_students_compliant_and_unknown_survive_blocked_discipline_queue`
failing its expected session-ID assertion at `tests/test_attendance_pipeline.py:67`.
The same assertion failed after loading HEAD versions of the affected production
modules and pipeline fixture in memory. No baseline files were overwritten.

## Physical validation still required

Restart the application to load the change. In an isolated test installation with
a disposable roster/database, check a clear compliant uniform, brief and held hand
coverage, removal of coverage, a genuine wrong uniform, fast passage, and two
students crossing. Repeat under the intended lighting and camera distance. Brief
coverage followed by clear compliance should create no incident; sustained clear
wrong clothing should still create one incident. Record missed/false incidents
and time to verdict before tuning `LiveConfig` timing or the visibility heuristic.
