# Entrance walking evaluation

Use an authorized disposable evaluation workspace. Candidate training and model activation are separate explicit actions. This guide does not authorize writing live attendance or disciplinary records.

## Prepare representative evidence

Use the intended entrance camera, mounting, resolution and lighting. Define the usable capture zone before recording and retain entry before a face becomes usable plus exit after visibility ends. Collect consented normal/brisk approaches, side angles, backpacks/jackets, pairs/crossings, occlusion and light variation. Include enrolled and deliberately absent-from-gallery participants. An unmatched face means identity unconfirmed; it is not proof of non-student status.

For clothing training, increase diverse Campus Uniform and Wrong Uniform examples first. A starting collection target is 50–100 usable distinct torso examples per category, not a guarantee of accuracy. Keep the normal minimum at five eligible unique images; exact source copies never supply diversity. Use the existing imports/duplicate choices/automatic torso processing and correct mislabels through inspection. Separate training, validation and final evaluation by complete passage/session and, where practical, clothing wearers before selecting frames. Never put neighboring frames from one passage into different splits. Face enrollment photos must be separate from evaluation frames, while enrolled evaluation subjects must legitimately exist in the private gallery.

## Label and compare identical footage

Use the existing annotation tool and schema guide in `docs/CAMERA_ASSESSMENT_EVALUATION.md`. Independently label every passage with face/body/torso geometry, entry/exit, first usable regions, identity aliases and garment truth. Clothing category and policy violation truth are different: establish the applicable permission/schedule before labeling a violation. Leave uncertain truth unknown; do not label from predictions.

Paths below are placeholders for locally authorized files, not files supplied in this checkout:

```sh
.venv/bin/python scripts/annotate_camera_replay.py --video /local/entrance.mp4 --every 1 --output /local/entrance.jsonl
.venv/bin/python scripts/replay_camera_assessment.py --video /local/entrance.mp4 --annotations /local/entrance.jsonl --evaluation-db /local/disposable-evaluation.db --identity-alias-map /local/private-aliases.json --mode baseline --body-backend cpu --output /local/baseline-results.json
.venv/bin/python scripts/replay_camera_assessment.py --video /local/entrance.mp4 --annotations /local/entrance.jsonl --evaluation-db /local/disposable-evaluation.db --identity-alias-map /local/private-aliases.json --mode adaptive --body-backend cpu --output /local/adaptive-results.json
```

Run sequentially, with the same footage, labels, models, device, power and warmup. Use new output paths each time. The replay copies the supplied evaluation DB to private temporary storage; supply a disposable evaluation gallery, not the production DB. Keep the alias map private and out of version control. Without appropriate gallery/truth, accuracy is unavailable, not zero or implicitly perfect. The `adaptive` mode uses the actual adaptive scheduler; `baseline` retains the legacy 500 ms dispatch for comparison. The older `candidate` mode remains a separate observation-only model/router experiment.

## Judge passages, not just frames

Compare time from zone entry and first usable evidence to correct identity and joint identity/uniform confirmation, including whether a correct result arrives before exit. Also compare wrong identities, false/missed violations, face-to-torso mismatches, unassessed passages, duplicates, freshness rejections, preview delivery and queue behavior. Report failures and never-usable passages in the denominator. An absence of false flags with mostly unassessed people is not a successful deployment result.

Investigate every wrong-person violation assignment. Set acceptable false-positive, false-negative, abstention and decision-before-exit rates with the campus owner before selecting a production policy. A small zero-error pilot does not prove a zero error rate. Review held-out results after tuning; do not repeatedly optimize on the final test.

## MacBook manual smoke before the walking session

Open Live Monitor on AC power, Low Power Mode off, and select the USB webcam by its actual view. Read the new status: **Capture** is measured delivered frames, **Requested** is the setting, **Reported** is the backend mode; preview/tracking/analysis are separate. Requested 30 and Reported 30 do not guarantee Capture 30.

In an isolated session, confirm immediate tracking, unresolved assessments, safe abstention for hidden/overlapping torsos, recovery after a person leaves/returns, camera switching, navigation and clean close. Start the walking session only when participants and independently labeled evidence are ready.

The adaptive scheduler is the new local normal-app default. For an explicit process-level rollback comparison, launch with `CBVMS_ASSESSMENT_POLICY=legacy`; no model activation or threshold change is involved. Do not enable unrelated observation/model/backend flags during the baseline/adaptive comparison.
