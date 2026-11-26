# Fresh student portal migration — started 2026-11-20, finalized 2026-11-21 (Asia/Manila)

The MacBook database `data/cbvms.db` is the authoritative campus source. The existing portal URL is **https://studentportal.bond**. The new resources are in the same Cloudflare account (`88e619a8bc929cbec00901fdadd3edc1`). This migration preserves the existing deployed application, recovery features, assets, and Durable Object; only the registration hash compatibility module and resource/secret bindings changed.

| Resource | Active migration target | Previous resource, retained |
| --- | --- | --- |
| Worker | `cbvms-student-portal` | Same Worker and URL |
| D1 name | `cbvms-student-portal-local-20261120` | `cbvms-student-portal` |
| D1 ID | `b3e37553-14c8-433d-b5d0-a8c6aa08ac1d` | `640d2258-ca44-45b3-b83a-5e1f0caec663` |
| Private R2 | `cbvms-student-evidence-local-20261120` | `cbvms-student-evidence` |
| Protected staging Worker | `cbvms-student-portal-local-test` | — |

Status: import, production switch, and ongoing scheduled publishing succeeded. Final reconciliation and public URL checks passed. No commits were made; unrelated local changes were preserved. Recovered branch `main`, HEAD `7d2acc4`; migration changes remain unstaged.

## Data and evidence

Imported all six local student accounts, 71 student-owned violations, 13 appeals, 187 student-owned notifications, enrollment/status and term/suspension histories, preferences, and 83 private evidence objects (71 originals and 12 appeal attachments). Student IDs, positive case IDs, appeal IDs, timestamps and associations are preserved, with immutable case identities and deterministic owner/case/content-hash object keys. Portal email keys are deterministic placeholders; actual contact information remains in the owned profile.

The full 52-table campus database is retained locally and in consistent SQLite backup/restore-checked snapshots. The remaining 24 violations are unowned unknown-person events, so they are not assigned to any student's portal. The existing portal has no attendance page/schema contract: 34 attendance summaries remain local and recoverable. Face encodings, enrollment photos, staff credentials and local security logs are not exported.

All six credentials are compatible: three legacy SHA-256 and three PBKDF2 accounts, with original credential versions and first-login state preserved. Three accounts require their existing first-login password change. No real password was guessed, entered, generated, or reset. Missing historical digest fields were computed from existing bytes, without modifying source evidence; no required migrated evidence is missing or mismatched. Supporting attachment metadata retains parent appeal/case and checksum associations in the snapshots; the current portal's existing evidence UI displays violation originals.

The previous cloud dataset (seven accounts and five queued actions at preflight) is retained separately. Its queued actions were not applied to this new local-source dataset.

## Publishing and implementation

- `core/portal_seed.py` and `scripts/prepare_portal_seed.py` build a restricted, validated offline export from a backup.
- `core/cloud_sync.py` publishes supported account hashes, active flags, owned snapshots, originals and appeal attachments. Digest/ownership failures stop publication. Protocol-v2 generation and durable run IDs recover interrupted commits without duplicates.
- `core/registration_sync.py` uses source-owned lifecycle updates; authenticated recycle/restore intents drain in order. Cursor advancement and local acknowledgment commit atomically. Independent cloud access blocks remain respected. Permanent deletion retains the project's explicit reconciliation guard.
- `data/cloud-sync.json` and `data/registration-sync.json` are private, ignored connections to the same source and `https://studentportal.bond`. `record_sync:false` keeps the scoped registration record publisher from competing with full protocol-v2 publication.
- The existing `com.cbvms.student-lifecycle` LaunchAgent runs `scripts/lifecycle_dispatcher.py --config .runtime/lifecycle-dispatcher/config.json` every 60 seconds. Its new `transport:portal` validates both connections and the local source/writer identity before any send, rejects unknown transport values, and publishes the local dataset. The Mac must be awake, online and logged in; a complete evidence upload can take several minutes. The desktop also starts its normal workers after restart. Publication locks are shared by database path.
- `sites/student-portal/cloudflare/wrangler.jsonc` now records the new D1/R2 resources. Do not deploy an older standalone bundle over production: this release uses the exact saved deployed modules with only `registration.mjs` recompiled.

## Verification evidence

Private evidence is in ignored `data/backups/portal-fresh-20261120/` (directory 0700, sensitive files 0600). It contains the original and restore-checked campus snapshots, prepared bundle/objects, Worker modules/settings/deployment manifests, tested-file hashes, previous dispatcher config, private connection files, and aggregate reports. The resumable private controller is `.runtime/fresh_portal.py`; never commit these exports or connections. The final deployment version is `414e181e-6297-4791-bff5-eeb46f3731d3`; actual bindings and deployed module bytes match the checkout/reviewed release.

Commands and observed results:

```sh
.venv/bin/python -B -m unittest tests.test_registration_sync tests.test_portal_seed tests.test_fresh_portal_dispatcher tests.test_cloud_sync tests.test_configure_student_cloud tests.test_lifecycle_delivery -q
# 74 tests passed, 16.893 seconds. Reused for unchanged files.
.venv/bin/python -B -m unittest tests.test_fresh_portal_dispatcher tests.test_lifecycle_delivery -q
# After final destination guards: 14 affected tests passed, 2.452 seconds.

# From sites/student-portal; Miniflare needs local socket permission:
node tests/fresh-portal.mjs ../../data/backups/portal-fresh-20261120
# PASS: exact deployed modules, six accounts, 71 original checksums, 83 objects,
# owned pages, cross-student denial, CSRF and synthetic password login.
node tests/fresh-registration.mjs
# PASS: supported hashes, retry preservation, lifecycle/session revocation,
# foreign source, stale/conflicting version denial and independent access blocks.

# From repository; provider/network access required:
.venv/bin/python -B .runtime/fresh_portal.py seed
# Initial atomic seed passed; object writes content-addressed and verified.
.venv/bin/python -B .runtime/fresh_portal.py stage-verify
# Six provider-created account sessions; three first-login gates;
# disposable local update + restoration published to actual D1/R2, generation 2.
.venv/bin/python -B .runtime/fresh_portal.py stage-registration-verify
# Six accounts preserved; synthetic archive/restore replay + session revocation.
.venv/bin/python -B .runtime/fresh_portal.py cutover
# Bindings and secrets changed; initial audit 401 during propagation.
.venv/bin/python -B .runtime/fresh_portal.py verify-production
# Subsequent authenticated audit passed; intended DB/R2, home/assets 200,
# anonymous /api/me 401, zero missing/mismatched original evidence.
.venv/bin/python -B .runtime/fresh_portal.py production-sessions
# Six real-account provider sessions, three owned dashboards/evidence checks,
# three first-login gates; genuine synthetic PBKDF2 login. Fixtures removed.
.venv/bin/python -B .runtime/fresh_portal.py enable
# Private connections enabled; existing LaunchAgent retargeted.
.venv/bin/python -B .runtime/fresh_portal.py reconcile
# Final accounts and snapshots match; 83 R2 checksums verified; zero FK errors.
# Only derived appeal_remaining_seconds is excluded; stored deadlines compare exactly.
```

A separate removable synthetic fixture also verified legacy SHA-256 login at the production URL. These are HTTP end-to-end checks, not manual browser login with a real student's password. Original account credential equality and all D1 relationships were checked separately. Scheduled production publications reached generation 10 at `2026-11-20T18:35:19.663Z` (2026-11-21 02:35:19 Asia/Manila), with six published students, 83 verified evidence objects, no pending work and no conflicts. Two earlier staged publications verified a disposable local update and restoration. `git diff --check` passed. The broader site's existing generated-wrapper/type errors were not repaired as part of this migration; the exact deployed runtime and changed module were exercised directly.

## Resume and rollback

Read private `state.json` and the aggregate reports first. Do not rerun seed after publishing starts: cloud snapshots are then live. Do not recreate already provisioned resources. The controller verifies identities and resource targets; use its phase guards and reconcile a lost response against cloud state.

Rollback version: `42d1e791-198d-49f4-a9c7-fea575f02a77` (also recorded in `deployments-at-cutover.json`). The previous D1, R2, Worker modules, settings and dispatcher config remain intact. Cloudflare versions preserve code, bindings, secrets and assets; data in attached resources is independent ([Cloudflare rollback documentation](https://developers.cloudflare.com/workers/versions-and-deployments/rollbacks/)).

To roll back, first stop any running new publication and preserve both datasets. Run:

```sh
.venv/bin/python -B .runtime/fresh_portal.py rollback
```

This disables new connection files and the dispatcher, deploys the saved prior version at 100%, verifies the old D1 binding, and restores the previous dispatcher config. It does not restore the campus database or erase new cloud data. Confirm `studentportal.bond` serves the old dataset; restore the old D1 name/ID and R2 name in `wrangler.jsonc` before a future code deployment. Keep the new source identity disabled for recovery; never rewind its generation against a changed cloud dataset. Review any submissions made after cutover before choosing which dataset to retain. Provider version retention limits apply, so keep the saved private modules/configuration. Read-only checks confirmed the rollback version and both old resources exist; an actual production rollback was not performed.

## Account test

Open https://studentportal.bond in a private browser window. Use the **local CBVMS student username and its current local password**, rather than credentials unique to the previous cloud dataset. Complete the prompted password change if required. Check profile/enrollment, violations and original evidence, appeals and notifications. Restart the desktop app to load the new connection files; allow several minutes for a subsequent local update to publish while the Mac is awake and online.

Remaining manual validation: sign in using your own existing local student password and inspect the browser workflow. No real student password login is claimed. Attendance and supporting-attachment viewing remain limited to the existing portal UI contract described above. No migration access/dependency blocker remains.
