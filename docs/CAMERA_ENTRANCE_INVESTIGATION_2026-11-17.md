# Entrance-camera latency investigation — 17 November 2026

Base: `7d2acc4` (`training`). Existing uncommitted candidate-startup/progress work was present and preserved. No active application, candidate worker or benchmark was found before camera work. Read AGENTS.md, the vision-eval skill, current live owners and October latency evidence before measuring. Ruflo/ToolSearch tools were not exposed by the available tool inventory. No delegation was needed for this targeted investigation.

## Confirmed observations

- Read-only AVFoundation inventory exposes two devices: **Web Camera** and **MacBook Air Camera**. Web Camera exposes 1280×720 modes at approximately 30 FPS and 10 FPS; no listed 60 FPS format. The advertised 60 FPS camera identity still needs user confirmation. OpenCV index 0 was tested; its association with a named device was not independently verified. The old benchmark hardcoded the misleading label “MacBook Camera”; that label is not device-identity evidence.
- With index 0, 1280×720, requesting **60 FPS** negotiated **30.00003 FPS** and delivered **20.25 frame reads/s** during a 12-second measurement. No camera settings or driver changes were made to force another format. Reasons for the missing 60 FPS mode (device specification, connection, driver, format, exposure) remain unproven.
- A normal native-dashboard full-mode measurement at 720p/requested 30 FPS, after 15 seconds warmup, lasted 25 seconds: **20.16 unique captured frames/s**, **20.16 unique preview submissions/s**, **7.52 tracking results/s**, **1.72 assessment results/s**. Capture p95 read interval was 67.14 ms. Worker queues stayed bounded and all camera/tracking/assessment workers stopped cleanly. No errors were reported; all four models were ready.
- This was an **empty-face scene**. Face localization median/p95 was **71.896/73.679 ms**; capture-to-tracking median/p95 **75.978/114.818 ms**. UI callback p95 was **2.245 ms**, render p95 **1.466 ms**. Face-embedding and uniform-inference samples were **zero**. The roughly 76 ms empty-scene assessment time cannot be reported as person recognition or uniform decision latency.
- The Mac was on **battery, Low Power Mode 1**, about 30% charge. AC profile Low Power Mode was 0. No power settings changed. This is a possible performance factor, not a measured causal explanation; October AC and current battery runs are not matched comparisons.
- `ui/dashboard.py` defaults to `REID_MIN_GAP_SECS=0.5` and tracking offers at least 0.12 seconds apart. The normal production route throttles assessments even when the worker has spare capacity. More camera FPS does not remove this throttle. Same-frame face landmarks/body association are already reused; analysis is off Tk with latest-only queues.
- `LiveState` defaults require 2 fresh identity observations and 3 supporting garment observations. The first observation establishes an identity candidate; garment confirmation starts at the second. For a fresh, continuously visible person with consistent evidence, a uniform violation can first be accepted on observation **4**. A deterministic actual-state-machine replay at exact 500 ms spacing accepted at **1.5 seconds after the first observation**; 250 ms spacing accepted at **0.75 seconds**. These are simulated scheduling/evidence intervals, excluding capture, model compute, missed detections, observation eligibility and UI delivery. They are not measured walking latencies or accuracy results.

The confirmed software contributor is therefore the observation cadence/confirmation pipeline, alongside a camera delivering less than its advertised rate and power conditions that merit a matched control. This does **not** establish the entire cause of the user's seconds-long face+torso delay. No enrolled walking passage was available in the measurement.

## Targeted change made

Only `scripts/benchmark_camera_runtime.py` changed:

- Added `--camera-index` (nonnegative), used by both capture-only and full native modes. Source labels now say USB Camera N with device name unverified instead of assuming index 0 is the built-in camera.
- Added `--assessment-gap-ms {250,500}` (500 default). A 250 ms choice is restricted to full-mode isolated tests. It overrides the dashboard constant only inside the benchmark's patch context, whose temporary roster and disabled writers already prevent production events.
- No application runtime defaults, recognition thresholds, confirmation counts, camera settings, gallery, active models or production records were changed. This prepares a controlled faster-cadence comparison without prematurely promoting an accuracy-sensitive change.

## Commands and evidence

All numeric evidence is in `output/camera-investigation-2026-11-17/`. No camera images, video, face embeddings or student identities were saved.

```sh
swift scripts/camera_formats.swift > /private/tmp/cbvms-camera-formats-20261117.json
# Inventory copied to output/.../formats.json
.venv/bin/python scripts/benchmark_camera_runtime.py --mode capture --source usb --fps 60 --width 1280 --height 720 --seconds 12 --warmup 3 --output output/camera-investigation-2026-11-17/capture60.json
CBVMS_TRACE=1 .venv/bin/python scripts/benchmark_camera_runtime.py --mode full --source usb --fps 30 --width 1280 --height 720 --seconds 25 --warmup 15 --output output/camera-investigation-2026-11-17/live30-before.json
.venv/bin/python -m unittest tests.test_monitor_performance tests.test_coordinated_monitor tests.test_live_state tests.test_recognizer_identity -q
```

Both benchmarks exited 0; **61 regression tests passed**, saved in `current-regression.log`. These verify existing frame ownership, association, confirmations, stale/cancellation behavior and identity assignment using fixtures; they do not certify walking accuracy. `confirmation-timing.json` records deterministic actual-LiveState output at both intervals, using `row/update` helpers from `tests.test_live_state`, four fresh frames and confidence .90. No threshold or code change was needed to generate it.

After the diagnostic script change:

```sh
.venv/bin/python scripts/benchmark_camera_runtime.py --help
.venv/bin/python scripts/benchmark_camera_runtime.py --mode capture --camera-index -1 --output /private/tmp/cbvms-invalid-camera.json
.venv/bin/python scripts/benchmark_camera_runtime.py --mode capture --source usb --camera-index 0 --fps 30 --width 1280 --height 720 --seconds 5 --warmup 1 --output output/camera-investigation-2026-11-17/capture30-explicit-index.json
CBVMS_TRACE=1 .venv/bin/python scripts/benchmark_camera_runtime.py --mode full --source usb --camera-index 0 --assessment-gap-ms 250 --fps 30 --width 1280 --height 720 --seconds 10 --warmup 10 --output output/camera-investigation-2026-11-17/live250-empty-check.json
.venv/bin/python -m py_compile scripts/benchmark_camera_runtime.py
git diff --check
```

Help/compile/diff checks passed; negative index rejected with expected exit 2. The explicit-index physical capture exited 0. The final 250 ms native check also exited 0: **2.6 empty-scene assessments/s**, **7.5 tracking results/s**, **20.1 captured frames/s**, **19.7 unique preview submissions/s**, no errors and all workers stopped. Face-embedding and uniform-inference samples remained zero. Compared with the earlier 500 ms run, this is a scheduling/load plumbing observation on sequential unlabeled empty scenes, not a matched walking or accuracy comparison. Tracking cadence and frame timing quantize offers; a 250 ms minimum does not guarantee four assessments per second. No claim of halving real decision latency is supported. Earlier baseline reports carry their original source fingerprints; do not claim those hashes include the later diagnostic-tool change.

## Next concrete action

1. Confirm that Web Camera is the user's new device and verify its OpenCV source index through the camera-selection preview. Investigate the actual model/connection-supported format if 720p60 is expected; the current Mac format inventory alone cannot establish why it is absent.
2. Use AC power with Low Power Mode disabled for a matched campus-like control; do not compare that causally with the present battery measurement.
3. With a consenting participant and an isolated test roster, observe several normal walking passages with usable face and torso. Compare 500 ms and 250 ms assessment intervals on the same authorized labeled recording (use existing replay/annotation tools for controlled accuracy), retaining the same identity/uniform thresholds and distinct-frame requirements. The benchmark interval option is for native scheduling/load validation; the separate replay tool currently retains its documented baseline cadence unless specifically extended.
4. Measure first usable face/torso, first correct identity, first correct stable uniform result, decision before exit, queue/preview load, identity swaps, false uniform violations, abstentions and duplicate events. The current empty-roster benchmark cannot verify identity or uniform decisions. Existing `scripts/probe_monitor_camera.py` offers an explicitly consented temporary in-memory identity without saving records, but self-calibration is not an independent identity-accuracy evaluation.
5. Promote a bounded, worker-aware faster assessment cadence only after the loaded timing/accuracy comparison supports it. Do not lower confidence/confirmation requirements merely to make the screen update sooner. Existing October observation-only freshness/MPS experiments remain experimental; this investigation does not enable them in the normal app.

Platform: actual macOS / Apple Silicon / AVFoundation / native Tk and installed operational model workers. Physical Windows and sensor exposure-to-output latency were not tested. Live photos, training jobs and active model selection were not modified. The remaining dependency for a complete walking diagnosis is an identifiable camera plus usable authorized participant/recording evidence.

## AC power + confirmed USB webcam follow-up — 17 November 2026

User explicitly requested another benchmark with AC connected, power saving disabled, external USB webcam, **no walking test**. The earlier camera/participation question had been delivered through `request_user_input_async` as a separate choice card; the user could not see it. Its content was explained directly in commentary. No additional participation or walking action was requested for these measurements.

### Recovery and conditions

Verified `pmset -g batt`: **AC Power, charging**; `pmset -g custom`: **Low Power Mode 0** for both AC and battery profiles. AVFoundation's video-device enumeration reported **index 0: Web Camera / AVCaptureDeviceTypeExternal**, **index 1: MacBook Air Camera / built-in**. All OpenCV runs explicitly used `--camera-index 0`. A separate native probe selected the external Web Camera **by name and device type**, avoiding reliance on the app's historical “MacBook Camera” label. Updated format inventory again shows 720p30 and 720p10 for Web Camera, with no 60 FPS mode.

No existing app, candidate worker, or camera benchmark was active before this follow-up. All camera runs were sequential. The six relevant source fingerprints match the preceding investigation (`ac-usb/recovery.json`), including the diagnostic script; the **61 passing regression checks** remain valid and were reused. No runtime/default/threshold changes were made in this follow-up. Candidate-training local work was preserved.

Actual platform: **macOS 26.5 (25F71), arm64**, OpenCV **4.10.0**, AVFoundation and native Tk. Ordinary CPU model placement retained. AC source and power settings are saved before/after each Python benchmark. All checked reports retained AC power throughout. Sequential scene differences prevent a strict causal power/cadence or accuracy comparison.

### Actual results and interpretation

1. **Capture-only, request 720p60, 3 s warmup + 12 s measurement:** negotiated **1280×720 / 30.00003 FPS**, delivered **20.167 frame reads/s**, 242 measured frames, no errors, capture thread stopped. This is essentially the same capture rate as the earlier battery result (20.25/s). AC power did not reveal a 60 FPS mode or materially improve capture delivery in these samples.
2. **Normal native dashboard, 500 ms assessment interval, 15 s warmup + 25 s measurement:** capture **20.12/s**, unique preview submissions **20.16/s**, tracking **7.56/s**, assessments **1.68/s**. Face-localization median/p95 **38.629/40.684 ms**, versus earlier battery/Low-Power-on **71.896/73.679 ms** in an empty-face scene. Current capture-to-tracking median/p95 **63.105/95.958 ms**; empty-scene capture-to-assessment **62.622/64.188 ms**. Zero face-embedding/uniform-inference samples. No errors; all workers stopped. This demonstrates faster localization under the current conditions; it does not isolate power from every possible environmental influence.
3. **Experimental interval 250 ms, same warmup/duration/USB settings:** capture **20.88/s**, unique preview **20.52/s**, tracking **7.52/s**, assessments **2.68/s**. Unlike the preceding run, faces were visible: **56 embedding calls**, median/p95 **94.907/106.384 ms**; **159 body-inference calls**, median/p95 **24.040/29.227 ms**. Face localization median/p95 **48.346/62.660 ms**, capture-to-assessment **168.472/188.352 ms**. Queue-assessment p95 **0.075 ms**. No walking test, identity calibration or production roster was used. Unknown faces against an empty test roster are not evidence of student identification accuracy. **Zero uniform classifier calls**; garment accuracy/completion remains unmeasured. All workers stopped, no errors. This is not a matched empty-scene comparison with run 2; increased loaded work explains why raw per-assessment duration cannot be compared as if only cadence changed.
4. **Independent native AVFoundation capture, no OpenCV/Tk/models:** selected the named **external Web Camera**, 1280×720 at supported configured **30.00003 FPS**, 3 s warmup + 12 s measurement. Delivered **242 frames / 20.167 callbacks/s**, presentation-timestamp median and p95 spacing both **50 ms**, session stopped cleanly. The approximately 20 FPS stream exists **before the app's preview/ML pipeline and outside OpenCV**. This rules out CBVMS's recognition/UI loop as the sole cause of the capture ceiling. It does not identify whether camera firmware, exposure, lighting, USB connection, or macOS driver behavior is responsible, and does not measure sensor exposure latency. A camera advertised as 60 FPS is not currently being delivered as such to macOS.
5. Final 500 ms control with faces present, same warmup/duration: **20.08 capture/s, 20.12 unique preview/s, 7.56 tracking/s, 1.68 assessments/s**. There were **41 embedding calls** (median/p95 **103.992/117.590 ms**) and **190 body-inference calls** (median/p95 **24.690/28.591 ms**). Capture-to-assessment median/p95 was **200.671/214.980 ms**, still not first-confirmed-decision latency. Zero uniform-inference calls. All workers stopped, no errors, AC throughout. This confirms that the 500 ms gate remains the throughput limiter in this observed workload even with faces present; the sequential scenes are not an identical-video accuracy comparison. No further unrelated tests or model/backend changes were justified.

### Exact commands and evidence

Evidence folder: `output/camera-investigation-2026-11-17/ac-usb/`.

```sh
pmset -g batt
pmset -g custom
swift /private/tmp/cbvms-camera-order.swift
swift scripts/camera_formats.swift
.venv/bin/python scripts/benchmark_camera_runtime.py --mode capture --source usb --camera-index 0 --fps 60 --width 1280 --height 720 --seconds 12 --warmup 3 --output output/camera-investigation-2026-11-17/ac-usb/capture60.json
CBVMS_TRACE=1 .venv/bin/python scripts/benchmark_camera_runtime.py --mode full --source usb --camera-index 0 --assessment-gap-ms 500 --fps 30 --width 1280 --height 720 --seconds 25 --warmup 15 --output output/camera-investigation-2026-11-17/ac-usb/live500.json
CBVMS_TRACE=1 .venv/bin/python scripts/benchmark_camera_runtime.py --mode full --source usb --camera-index 0 --assessment-gap-ms 250 --fps 30 --width 1280 --height 720 --seconds 25 --warmup 15 --output output/camera-investigation-2026-11-17/ac-usb/live250.json
swift /private/tmp/cbvms-native-usb-rate.swift > output/camera-investigation-2026-11-17/ac-usb/native-capture.json
CBVMS_TRACE=1 .venv/bin/python scripts/benchmark_camera_runtime.py --mode full --source usb --camera-index 0 --assessment-gap-ms 500 --fps 30 --width 1280 --height 720 --seconds 25 --warmup 15 --output output/camera-investigation-2026-11-17/ac-usb/live500-repeat.json
```

Device order and formats are retained in `device-order.json` and `formats.json`. The native probe's complete source is retained as `native-capture-probe.swift`; it saves **numeric counts/timings only**. Its first attempt failed at compile time because `.inputPriority` is unavailable in macOS. That error remains in `native-capture-initial-compile.log`; changing the temporary probe to `.hd1280x720` followed by explicit active-format selection fixed it. The successful run exited 0 with an empty `native-capture.log`. No application source change was involved.

No images, video, embeddings or student IDs were saved. All operational ML reads used the existing installed models, with a disposable empty roster and suppressed business writers. Native capture did not change exposure or focus controls. No production model activation, candidate training, or walking test occurred.

### Next changes supported by this evidence

- Keep AC power/Low Power Mode off as the performance control, while treating the camera delivery issue separately.
- Investigate the webcam's actual model/specification, USB path and available 720p modes; don't promise that raising the app's FPS slider will produce 60 FPS. Native timestamps prove the current external stream is near 20 FPS, even with a nominal 30 FPS configuration.
- The bounded faster assessment cadence remains the first software experiment. It increases assessment opportunities while preserving the existing confirmation counts/thresholds. It is still confined to the isolated benchmark; no production promotion follows from unlabeled/nonwalking runs.
- To establish a faster *correct* uniform decision, a later authorized face+torso passage and separate test identity/gallery are needed. Current observations establish localization, embedding and body-compute timings, but no confirmed student or assessed uniform outcome. This follow-up intentionally stops before walking as requested.

Final recovery: all four Python benchmarks and the native capture probe exited **0**; every camera/analysis worker stopped, no reported benchmark errors, AC power throughout. Base classifier, production classifier and active-pointer path hashes/absence matched before and after (`ac-usb/summary.json`). `git diff --check` passed. No new application code changes were made; only retained evidence and this checkpoint were updated in the AC follow-up.

## Same hub, alternate USB-C port — 17 November 2026

User moved the existing hub to the MacBook's other USB-C port and requested another check. Verified AC power, charging, Low Power Mode 0; no prior camera/test process was active. No walking or model test was needed for this capture comparison.

Results with the actual external webcam:

- Same 1280×720, requested 60 FPS, 3 s warmup + 12 s capture measurement: **20.167 FPS** on the new port, exactly matching the preceding AC control's **20.167 FPS**. Backend still reports **30.00003 FPS**; format inventory still exposes 720p30 and 720p10, no 60 FPS mode.
- The independent native probe selected **Web Camera by name/external device type** and delivered **242 frames / 20.167 FPS**, with median/p95 PTS spacing **50 ms**. Session stopped cleanly. This independently confirms that the result belongs to the external camera rather than the built-in one.
- No capture errors, all probes exited 0, AC throughout. No images/video/embeddings/student data were saved. No application behavior changed.

Device identity correction: raw `AVCaptureDevice.devices(for: .video)` enumeration changed to built-in first/external second after reconnecting. Initial commentary incorrectly concluded that OpenCV's USB index therefore changed to 1. An index-1 check yielded about 29.917 FPS with incompatible reported settings; that result is the **built-in camera**, excluded from this comparison. Inspection of the [OpenCV 4.10.0 AVFoundation implementation](https://github.com/opencv/opencv/blob/4.10.0/modules/videoio/src/cap_avfoundation_mac.mm#L352-L375) confirmed that it combines video/muxed devices and sorts by unique ID before selecting an index. Reproducing that algorithm without printing/storing identifiers confirmed **OpenCV index 0 = Web Camera, index 1 = MacBook Air Camera**. The first index-0 measurement was valid after all, and has been retained as `capture60.json`; the index-1 control is `excluded-built-in-index1.json`. Commentary was corrected. Do not use the raw device-order output as an OpenCV index map or conclude that camera preferences broke from this reconnect.

Evidence: `output/camera-investigation-2026-11-17/alternate-port/`: `device-order.json`, `opencv-device-order.json/.swift/.log`, `formats.json`, `capture60.json`, `native-capture.json/.log`, excluded built-in control and `summary.json`. A filtered `ioreg -p IOUSB -a` query returned no product rows (`usb-topology.json`); it did not establish hub model, link speed or bandwidth limits.

Commands: same prior capture command with `--camera-index 0 --fps 60 --width 1280 --height 720 --seconds 12 --warmup 3`, output under `alternate-port`; native probe rerun using retained `ac-usb/native-capture-probe.swift`. `git diff --check` passed. No source changes or unrelated regression reruns were needed.

Conclusion: **moving the same hub to another MacBook USB-C port did not resolve the 20 FPS delivery**. It neither proves that the hub is faulty nor rules out the hub, webcam exposure/firmware or macOS driver. The next connection-isolation test needs a different suitable adapter/hub or a direct connection; camera model/specification and exposure/lighting checks remain useful. No replacement hardware purchase is justified by this port comparison alone.

## Webcam moved to another port on the same hub — 17 November 2026

User changed the webcam’s USB port on the hub and requested the same check. Verified AC power and Low Power Mode 0; no existing camera owner. Re-enumerated using the OpenCV-compatible sorting helper: external Web Camera remains index 0. Supported 720p modes remain approximately 30 FPS and 10 FPS; no 60 FPS mode appeared.

Repeated capture command with `--mode capture --source usb --camera-index 0 --fps 60 --width 1280 --height 720 --seconds 12 --warmup 3`, output `output/camera-investigation-2026-11-17/alternate-hub-port/capture60.json`: negotiated 720p/30.00003, delivered **20.167 FPS**, no errors, capture thread stopped, AC throughout. Retained native probe selected external Web Camera by name and independently delivered **20.167 FPS**, median/p95 presentation timestamp interval approximately 50 ms, session stopped. Both exited 0. No images, video, embeddings, student records, or model changes; no walking test. No application code edits. Source hashes unchanged, so prior relevant passing checks were reused; `git diff --check` passed.

Evidence under `alternate-hub-port/`: OpenCV device ordering, available formats, capture/native reports and `summary.json`. The same hub on different MacBook and hub ports has now produced the same approximately 20.17 FPS. This does not isolate the hub itself or prove the camera defective. A different suitable adapter/hub/direct connection and exact webcam model/exposure investigation remain the next discriminating checks.

## Subsequent implementation

The authorized scheduling/FPS-feedback implementation is recorded in `docs/LIVE_ASSESSMENT_CHECKPOINT.md`, with manual/evaluation steps in `docs/ENTRANCE_WALKING_EVALUATION.md`. The local normal-app scheduler now offers unresolved passages at a 250 ms minimum when capacity is available, retaining 500 ms settled refresh and all existing evidence gates. Earlier fixed-500/default observations above describe the historical controls; they are not the new default. Camera delivery remains a separate measured limitation, and walking accuracy remains unverified without labeled evidence.
