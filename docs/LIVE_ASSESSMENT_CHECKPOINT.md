# Live assessment scheduling and capture feedback — 17 November 2026

Base commit `7d2acc4`; all changes remain available for review. Existing candidate-startup and import work preserved. Applied CBVMS vision-eval/verify guidance and one Codex on Crack builder for `core/camera.py` plus `tests/test_camera_fps.py`; exact crack_builder route succeeded. Root owned architecture, scheduling, UI, replay and final verification. Ruflo tools were unavailable in the exposed tool inventory.

## What changed

- `core/assessment_schedule.py`: one bounded pending original localized frame, atomic idle-only dispatch, 250 ms minimum for unresolved/new passages, existing 500 ms refresh for settled identities/uniforms and confirmed unknowns. Empty scenes retain 500 ms cadence. A new/ambiguous/unassessed person makes the complete frame eligible for fast assessment, preserving all people on that frame. Pending selections expire after 500 ms, with existing task cancellation/model freshness/ownership gates retained. Camera/session/toggle changes and gallery/navigation/close resets discard scheduler state. At most 64 settled passage tokens, never student IDs or embeddings. Outcomes select cadence only; no identity or garment prediction is copied as evidence to another frame.
- `core/live_pipeline.py`: idle-only offers are checked atomically against active/queued/stopped work; a bounded result callback updates cadence. Worker stop racing with dispatch cannot leave an orphaned request. Model work remains off Tk and serialized; persistence and freshness guards remain.
- `ui/dashboard.py`: adaptive schedule is the local normal default, with `CBVMS_ASSESSMENT_POLICY=legacy` rollback. Existing observation-only candidate routers remain separate. UI reports **Capture / Requested / Reported FPS**, plus preview/tracking/analysis rates. Older camera wrappers without telemetry safely display unavailable values. No native backend reads occur on Tk.
- `core/camera.py`: cached owner-thread backend settings and a bounded 30-sample monotonic delivery-rate estimate. Release/reconnect resets metrics; stale/insufficient delivery has no invented rate. Sensor FPS is not claimed.
- `scripts/benchmark_camera_runtime.py`: explicit legacy/adaptive policy selection, same existing interval controls for legacy trials, final native FPS label/metrics retained in numeric reports. Default benchmark policy stays legacy for reproducible old commands.
- `scripts/replay_camera_assessment.py`: `--mode adaptive` uses the same actual scheduler on identical annotated footage; legacy baseline and old candidate mode remain available. Added `docs/ENTRANCE_WALKING_EVALUATION.md` with collection, split isolation, exact commands and acceptance guidance.
- Tests: `tests/test_assessment_schedule.py`, `tests/test_camera_fps.py`, opt-in `tests/test_assessment_real_pipeline.py`; corrected the fake CPU model interface in `tests/test_live_model_safety.py` so its concurrency test actually reaches both predictors. No detector/threshold behavior was changed for that correction.

Identity thresholds, garment confidence gates, confirmation counts, face/body association, unknown rejection, model weights, policy eligibility, event cooldowns, exact-duplicate handling, the five-photo training minimum and production activation are unchanged. Same-frame landmarks/body localization were already reused; tests confirm no duplicate body inference in recognition. No unverified cross-frame identity/embedding cache was introduced. A higher cadence is not evidence of improved model accuracy.

## Camera information and limitation

The supplied screenshot identifies a generic Web Camera, VID/PID **32e6:9221**, USB **480 Mb/s**. A filtered `IOUSBHostDevice` read matched these public model IDs and USB 2.0 descriptor (`usb-model.json`); no serial/location identifier was retained. This does not provide a reliable commercial model/manual or prove a 60 FPS mode. AVFoundation exposes 720p30 as `420v` and 720p10 as `yuvs`; these are exposed media formats, not proof of the on-wire USB encoding. No automatic exposure/driver/hub changes were made.

Actual USB webcam is OpenCV index 0 (matched to OpenCV ordering). Current 720p physical runs delivered approximately **25 FPS**, compared with earlier approximately 20 FPS. This variation is not attributed to the new scheduler: the legacy control also delivered 25 FPS. A separate native **640×480** supported-30 probe delivered **25.083 FPS**, with 40 ms PTS spacing. Lowering resolution did not achieve 30 in that probe, so the app resolution was not reduced. A guaranteed 30 FPS source remains unproven; the camera/driver/exposure/connection delivery limitation cannot be removed by adding frames or changing the UI counter.

## Focused verification

Evidence: `output/live-assessment-improvements/`. No physical walking run, live student enrollment/record writes or model activation occurred.

```sh
.venv/bin/python -m unittest tests.test_camera_fps tests.test_usb_camera tests.test_coordinated_monitor tests.test_live_dashboard tests.test_live_pipeline tests.test_live_state tests.test_recognizer_identity tests.test_monitor_performance -q
```

**126 passed**, `initial-checks.log`. Worker additionally reported 7 camera/USB checks with system Python; root's venv run supplies the project-dependency evidence. Worker could not import a Tk preview test in system Python; root's venv/native checks below resolve that environment limitation.

```sh
.venv/bin/python -m unittest tests.test_live_model_safety tests.test_assessment_schedule tests.test_camera_fps tests.test_camera_switching tests.test_camera_activation tests.test_camera_replay tests.test_live_persistence tests.test_live_notifications tests.test_coordinated_monitor tests.test_live_state tests.test_recognizer_identity tests.test_live_dashboard tests.test_live_pipeline tests.test_monitor_performance -q
```

**189 passed**, `integration-final.log`. Initial run's sole failure was the pre-existing fake detector model lacking `.to()` and CPU parameter placement; source `core/person_detector.py` is unchanged. Updated the fake to implement the real interface, retaining the expectation of 12 serialized calls and maximum overlap 1. Initial and isolated failures retained.

```sh
.venv/bin/python -m unittest tests.test_assessment_schedule tests.test_live_dashboard tests.test_camera_fps tests.test_monitor_performance tests.test_uniform_pipeline_profile -q
.venv/bin/python -m unittest tests.test_assessment_schedule tests.test_live_pipeline -q
.venv/bin/python -m unittest tests.test_live_monitor_native_ui -v
```

**42 passed** in `affected-final.log`; **42 final worker/pipeline checks passed** in `worker-race-final.log`. **6 native UI checks passed** in `native-ui-final.log`. An initial native check printed a fake-camera missing-method feed error despite test success; root fixed the UI capability fallback and reran the affected checks. Final native log has no feed error (only the existing CTk image-type warning). No orphaned worker/timer result from the benchmarks. Stop-race regression explicitly pauses an idle offer across shutdown and verifies no queued request survives.

```sh
.venv/bin/python scripts/replay_camera_assessment.py --video output/uniform-walkthrough-evaluation/generated-still-smoke.avi --annotations output/uniform-walkthrough-evaluation/generated-still-smoke.jsonl --mode adaptive --body-backend cpu --output output/live-assessment-improvements/adaptive-replay.json
CBVMS_REAL_ASSESSMENT_SMOKE=1 .venv/bin/python -m unittest tests.test_assessment_real_pipeline.RealAssessmentPipelineTests -v
```

Both exit 0. Replay uses 12 repeated public-still frames, no labeled passages; reports accuracy unavailable. Real-model test uses a single-person crop of the installed public Zidane asset and one pseudonymous **in-memory same-image** enrollment; both policies execute real face detection, embeddings, body association and the uniform classifier with no business writer. The successful run measured first identity confirmation **legacy 0.755 s / adaptive 0.512 s**, and **7 / 12 actual classifier calls**, respectively. This is a narrow fixture observation, not independent identity/garment accuracy or walking latency.

Two initial fixture expectations were corrected without weakening safeguards: the original two-person still was correctly rejected for torso overlap; a single-person suit-jacket crop then reached the classifier but remained inconclusive. Expecting a confident garment decision on an unlabeled out-of-domain image was incorrect. Final test verifies real classifier calls and identity completion, retaining any garment abstention. Initial overlap/inconclusive reports and logs remain. No threshold was lowered and no forced uniform result was added.

```sh
CBVMS_TRACE=1 .venv/bin/python scripts/benchmark_camera_runtime.py --mode full --source usb --camera-index 0 --assessment-policy legacy --assessment-gap-ms 500 --fps 30 --width 1280 --height 720 --seconds 25 --warmup 15 --output output/live-assessment-improvements/legacy-usb.json
CBVMS_TRACE=1 .venv/bin/python scripts/benchmark_camera_runtime.py --mode full --source usb --camera-index 0 --assessment-policy adaptive --fps 30 --width 1280 --height 720 --seconds 25 --warmup 15 --output output/live-assessment-improvements/adaptive-usb.json
```

Actual macOS 26.5 arm64 / AC / Low Power Mode off / USB Web Camera / native dashboard / CPU, disposable empty roster, saved events suppressed. Legacy: **25.16 capture, 25.08 preview, 7.52 tracking, 1.80 assessments/s**. Adaptive: **25.36 capture, 24.40 preview, 7.56 tracking, 1.92 assessments/s**. Mostly empty/unknown scenes intentionally retain the old settled refresh; no large steady-state throughput claim is made. Scenes differed: embedding samples **12 / 9**, body samples **48 / 26**, uniform samples **0 / 0**. All models ready, no errors, all workers stopped, real requested/reported/delivered FPS labels retained. These are sequential workload observations, not a controlled accuracy comparison.

The final camera-wrapper fallback and stop-race guard changes followed these physical measurements. For the actual CameraCapture and non-stopped offers, those edits preserve the measured path; affected unit/native checks were rerun. No repeated hardware runs were justified solely by those bounded fixes.

Compile checks and `git diff --check` passed. Protected model hashes/absence and final source fingerprints are in `summary.json` / `source-sha256.json`. Native capture diagnostic source retained as `native-480p.swift`. No images or embeddings were written by these tests; the already-installed public fixture was read only.

## Remaining evidence and next action

Local implementation/automated checks are complete. **Maintained walking accuracy is not yet demonstrated**: no labeled campus walking recording or authorized independent evaluation gallery was supplied. Physical Windows and new accelerator execution were not tested. CPU/model thresholds and resolution remain unchanged. No camera can be promised a measured 30 FPS merely from its configured cap.

Next action: review local diff, open Live Monitor to confirm the FPS status, then follow `docs/ENTRANCE_WALKING_EVALUATION.md` with independently labeled normal/brisk/crossing/occluded passages. Compare baseline and adaptive on identical footage and review wrong-person/false-violation/miss/abstention/decision-before-exit outcomes before campus rollout. Collect varied training examples where the evaluation reveals errors. Candidate training and production activation remain explicit separate actions; no model was trained or activated here.
