# ClipForge V2.0.6 — Consolidated Stability and Performance Repair Report

**Base Version:** ClipForge AI V2.0.5 (`v2.0.5-dev`, commit `66c6f73`)  
**Target Version:** ClipForge V2.0.6 (Final Verified Corrective Maintenance & Stability Release)  
**Operating Budget:** Strictly \$0 (zero paid APIs, cloud services, or external runtimes)  
**Target Hardware & OS:** AMD Ryzen 5 5500H, NVIDIA RTX 2050, 8 GB RAM; Windows 10/11 & Ubuntu Linux  
**Public Distribution Status:** Local / private development build only (`public_release_ready: false`)

---

## Executive Summary of Verification

Authoritative verification was performed in an isolated **Python 3.11.9** virtual environment (`venv311`) with `requirements.txt`, `requirements-creator.txt`, and `tzdata` installed (`ffmpeg` & `ffprobe` on `PATH`; `pip check` clean; `clipforge_accounts.py doctor` reported zero missing runtime components; standalone `tools/validate_v206_release.py --json` passed all manifest, enumeration, dependency, provisioning, and private candidate export checks while maintaining `public_release_ready: false`).

- **Authoritative Regression Run (`Python 3.11.9`, `tests/run_regression.py`):**
  - **Total Suites Executed:** 64 (63 baseline suites + expanded 14-test `tests/test_v206_stability_repair.py`)
  - **Passed Without Skips:** 56 / 64
  - **Passed With Platform/Optional Skips:** 8 / 64 (10 skipped checks total on Windows: 7 symlink/Playwright/optional desktop skips + 3 `test_v2_linux_profiles.py` POSIX-only checks)
  - **Failed:** 0 / 64 (`exit code 0`)
- **Non-Target Interpreter Observations (read-only checks on host):**
  - **Python 3.11** remains the required runtime (`setup_environment.py` / `Setup_ClipForge.sh`). Outside the Python 3.11 venv, host Python 3.13/3.14 do not hold the compiled media/AI dependencies.

---

## Final Corrective Review Hardening Summary (Sections 1–11)

1. **Upgrade Installer Locking, Baseline & Backup/Rollback Integrity (`tools/install_v206_upgrade.py`, `install_v206.py`, `ROLLBACK.md`):**
   - **Locks Held Continuously:** Replaced unlock-after-probe `verify_target_idle()` with context-managed `acquire_target_locks(target, probe_only=dry_run)` holding `data/master.lock`, `data/creator_jobs/creator.lock`, `data/shared_processing.lock` (plus account-shared `render.lock`), `data/inbox.lock`, `data/profile_creation.lock`, root locks, and every `data/profiles/*/config*.yaml` orchestrator/publisher lock in deterministic sorted order across backup, file writes, post-write verification, and any automatic interrupted-install rollback (`already_locked=True`).
   - **Fail-Closed Verification:** Removed silent `except Exception: return`; loads `pipeline/application_lock.py` directly from `target` via `importlib.util`, fails closed if missing/broken, checks `workspace.erasing`, and detects live OS processes/Creator/Orchestrator PIDs referencing `target`.
   - **V2.0.5 Baseline Verification:** `MANIFEST_V206.json` embeds V2.0.5 baseline SHA-256 hashes (no GitHub access required at install time); accepts verified V2.0.5 files or identical V2.0.6 files, and refuses unexpected local edits or missing baseline files prior to backup/mutation.
   - **Rollback & Post-Upgrade Edit Protection:** Verifies `backup_manifest.json` target binding, complete backup hash parity, path traversal/symlink/junction safety, and protected user paths before modifying any file; records `post_install_sha256` and refuses rollback if the operator edited upgraded/added files afterwards (unless `--force-rollback` is passed). Preserves all configs, tokens, DBs, and media.
2. **Upload Protocol Failure Classification (`pipeline/youtube_uploader.py`, `pipeline/publishing_worker.py`):**
   - Step 1 (`POST ?uploadType=resumable`): pre-transmission checks (`AuthFailure`, `ServerNotFoundError`, `socket.gaierror`, `ConnectionRefusedError`), explicit `4xx` client rejections (`UploadSessionRejectedError`, non-retryable -> `failed`), and explicit `429` throttling (`UploadRateLimitError`, retryable -> `retry_wait`) carry `_clipforge_proven_not_started = True`.
   - Gateway/temporary server failures (`408`, `500`, `502`, `503`, `504`), unexpected `3xx`/`2xx != 200`, HTTP `200` missing/invalid `Location` headers, and post-connect/mid-POST network drops (`TimeoutError`, `ConnectionResetError`, etc.) transition immediately via `UploadSessionAmbiguousError` / `require_reconciliation` to **`reconciliation_required`** without blind retry.
   - Mid-upload `next_chunk()` failures retry solely against the persisted `session_uri` with `request._in_error_state = True`, or reconcile on `404`/`410`/exhaustion.
3. **YouTube API Quota Optimization (`pipeline/youtube_schedule_status.py`, `pipeline/master_dashboard.py`):**
   - Tightened bounds: `REFRESH_SECONDS = 1800`, `IDLE_REFRESH_SECONDS = 3600`, `MIN_REFRESH_SECONDS = 120`, `MAX_PAGES = 5` (bounded <= 11 cold / <= 10 warm calls; incomplete pagination strictly sets `complete = False`).
   - Added 6h `(channel_id, token_binding)` `uploads` playlist ID caching (saving 1 `channels.list` call on subsequent scans), `MIN_REFRESH_SECONDS` shared response caching, concurrent in-flight scan coalescing, adaptive idle vs active intervals, and exponential error backoff up to 6 hours.
   - **Estimated Daily API Call Usage** (analytical estimate from verified 1-page cold=3 / warm=2 call counts and max-page=5 warm=10 call bound; not live quota telemetry):

| Active Profiles | V2.0.5 Continuous 600s Max (41 calls) | V2.0.6 Typical 1-Page Idle (3600s) | V2.0.6 Typical 1-Page Active (1800s) | V2.0.6 Bounded 5-Page Active Max (1800s) |
| --- | ---: | ---: | ---: | ---: |
| **1 Profile** | ~5,904 units/day | ~52 units/day | ~100 units/day | ~484 units/day |
| **3 Profiles** | ~17,712 units/day | ~156 units/day | ~300 units/day | ~1,452 units/day |
| **5 Profiles** | ~29,520 units/day | ~260 units/day | ~500 units/day | ~2,420 units/day |

4. **OAuth Refresh Concurrency (`pipeline/token_store.py`, `pipeline/youtube_auth.py`, `pipeline/channel_connection.py`, `pipeline/privacy_revocation.py`, `pipeline/master_dashboard.py`, `pipeline/channel_lifecycle.py`, `pipeline/oauth_errors.py`):**
   - Centralized `acquire_token_lock` (`<token>.lock`) + per-path `inprocess_token_mutex` across `YouTubeAuth`, `remote_scan`, interactive consent verification, `privacy_disconnect`, `privacy_revocation.revoke`, and profile `_purge`.
   - Enforced `expected_identity`, `require_existing` (checked before lock creation so deleted profile directories are never recreated), and `before_save` consent checks inside `.token.lock` so concurrent refreshes serialize and stale background scans never overwrite newer credentials or resurrect revoked/deleted grants.
5. **Cross-Platform Path Portability (`pipeline/channel_lifecycle.py`, `pipeline/channel_profiles.py`, `pipeline/workspace_auth.py`, `pipeline/creator_jobs.py`, `main.py`, `pipeline/orchestrator.py`, `pipeline/processing_worker.py`, `pipeline/processing_executor.py`, `pipeline/publishing_worker.py`, `pipeline/lifecycle.py`):**
   - Enhanced `channel_lifecycle.local_path()`, `resolve_config_paths()`, and `migrate_portable_paths()` to cleanly translate ClipForge profile-owned paths (`data/profiles/<name>/...`, `credentials/profiles/<name>/...`, `data/creator_jobs/...`, `data/creator_assets/...`) across Windows/Linux and moved workspace roots while preserving legitimate external storage untouched (`D:\Media`, `/mnt/nas`) and keeping `create_profile` / `inside` isolation strict.
6. **Shutdown & Containment (`pipeline/orchestrator_state.py`, `pipeline/orchestrator.py`):**
   - Added session-scoped `OrchestratorState` termination tracking (`session_id`, `_ended_sessions`) plus `stop_event` checks in `run_periodic_tasks()` and `update_health()`, preventing lingering daemon threads from writing telemetry or reading queues after orchestrator stop/lock release. Verified with real native Windows `CTRL_BREAK_EVENT` child subprocess tests.
7. **Performance, Visibility Holds & Duplicate Policy (`pipeline/process_containment.py`, `pipeline/audio_extraction.py`, `pipeline/video_editor.py`, `pipeline/creative_editor.py`, `pipeline/transcription.py`, `pipeline/duplicate_intelligence.py`, `pipeline/lifecycle.py`):**
   - Replaced fixed `timeout=1800` FFmpeg limits with workload-aware `ffmpeg_timeout()` supporting multi-hour podcasts/livestreams up to 18,000s (extraction/transmux) and 7,200s (rendering).
   - Clarified `Transcriber` docstring accurately: `Transcriber` weights cache on disk across separate per-job worker subprocesses (`processing_executor`, `creator_jobs`), while in-memory model reuse applies only within a single `ClipForgeAI` process. Fixed chunk overlap boundary deduplication and non-overlapping segment timestamp trimming.
   - Cached failed `h264_nvenc` encoder probes per `VideoEditor` instance and real-process cache so subsequent clips skip failed GPU initialization.
   - Added `DuplicateIndex.assess()` returning `unfingerprinted_prior_ids`, `unfingerprinted_uploaded_ids`, and `coverage_status` explicitly alongside `duplicates.block_on_incomplete` policy enforcement.
   - Strengthened `verify_visibility_holds()` to fail closed without `channels()`, guard against propagation delays (`< 300s`), and reject deletion claims contradicted by the uploads playlist.
8. **Standalone Release Validator (`tools/validate_v206_release.py`, `tools/build_release_candidate.py`):**
   - Validates source manifest + syntax (`REQUIRED` + `EXTRA`), regression enumeration (`>= 64` suites including `test_v206_stability_repair.py`), `requirements-creator.txt` & Python/FFmpeg dependencies, fresh isolated workspace provisioning (`CLIPFORGE_LOCAL_ONLY.txt`), `production_ready: false`, private test candidate ZIP generation, zero private data leakage, and explicit skip reporting.

---

## Original Finding-by-Finding Remediation Matrix

### Critical Findings

#### `CRIT-01` — Smart-crop & fallback layout rejection in quality validation and backlog revalidation
- **Confirmed Root Cause:** Renderer returned `'face_guided_crop'` and `'blurred_background_fallback'`, whereas `sample_quality()` and `backlog_quality.revalidate()` only accepted canonical keys `'smart_crop'` and `'blurred_background'`. `revalidate()` also rejected human-reviewed `'manual review configured'` clips and used unguarded registry lookups.
- **Files Modified:** `pipeline/intelligent_editing.py`, `pipeline/backlog_quality.py`
- **Correction Implemented:** Added `canonical_layout()`, updated `sample_quality()` and `revalidate()` normalization, excluded `'manual review configured'` on `human=True`, and raised explicit `ValueError` for missing registrations/sources.
- **Regression Test:** `tests/test_v206_stability_repair.py::V206RepairTests::test_crit01_smart_crop_and_fallback_validation` (real FFmpeg H.264/AAC renders + failure border checks).
- **Actual Testing Result:** Passed cleanly on Python 3.11.9.
- **Remaining Limitations:** Neural `YuNet` accuracy on live footage was not benchmarked live; geometry framing validated deterministically.

#### `CRIT-02` — Linux/POSIX workers skipped stale processing job recovery
- **Confirmed Root Cause:** `ProcessingWorker` wrapped `recover_stale_jobs()` in `if os.name == 'nt':`.
- **Files Modified:** `pipeline/processing_worker.py`
- **Correction Implemented:** Removed OS guard so expired `'running'` heartbeat leases recover across both Windows and Linux/POSIX under `shared_processing.lock`.
- **Regression Test:** `tests/test_v206_stability_repair.py::V206RepairTests::test_crit02_and_high05_linux_recovery_signals_containment_and_multiworker`.
- **Actual Testing Result:** Passed under mocked POSIX mode; native Linux kernel execution requires Ubuntu validation (instructions below).

#### `CRIT-03` — Upload recovery confused proven pre-upload failures with ambiguous upload outcomes
- **Confirmed Root Cause:** Upload errors lacked HTTP-phase provenance, causing both safe pre-upload failures and unsafe ambiguity cases to be handled inconsistently.
- **Files Modified:** `pipeline/youtube_uploader.py`, `pipeline/publishing_worker.py`
- **Correction Implemented:** Added `UploadPrestartError`, `UploadSessionRejectedError` (`4xx != 408/429`), `UploadRateLimitError` (`429`), and `UploadSessionAmbiguousError` (`408/5xx/3xx/200-no-Location`), keeping lost Step 1 POST responses and ambiguous statuses strictly in `reconciliation_required`.
- **Regression Test:** `V206RepairTests::test_crit03_upload_prestart_retry_vs_ambiguous_reconciliation` & `V206FinalAuditTests::test_sec04_upload_protocol_failure_matrix` (covering `400`, `403`, `429`, `500`, `502`, `503`, `504`, `200` without `Location`, `TimeoutError`, `ConnectionResetError`, `ServerNotFoundError`, `TransportError`, and mid-upload `next_chunk()` resume).
- **Actual Testing Result:** Passed on Python 3.11.9.
- **Remaining Limitations:** Tested against fake HTTP/Google transport doubles; live YouTube resumable uploads prohibited offline.

---

### High Findings

#### `HIGH-01` — Dependency installation gaps and eager Creator Studio import crashes
- **Confirmed Root Cause:** `setup_environment.py`, `requirements.txt`, `doctor()`, and `workspace_setup.ROOT_FILES` omitted `requirements-creator.txt` (`python-multipart`, `Pillow`); `CreatorUI` eagerly imported `python_multipart`.
- **Files Modified:** `setup_environment.py`, `requirements.txt`, `clipforge.py`, `clipforge_accounts.py`, `pipeline/creator_ui.py`, `pipeline/workspace_setup.py`, `pipeline/intelligent_editing.py`
- **Correction Implemented:** Wired `-r requirements-creator.txt`, `doctor()` checks, lazy import in `CreatorUI.post()`, and added `'requirements-creator.txt'` to `ROOT_FILES`.
- **Regression Test:** Verified in `test_med_and_high01_*` and `tools/validate_v206_release.py`.
- **Actual Testing Result:** Passed (`pip check` clean, `doctor` clean, `validate_v206_release.py` passed).

#### `HIGH-02` — Creator Studio queued clips blocked under `editing_v12`
- **Confirmed Root Cause:** Creator Studio skipped `.editing.json` validation generation and loop exceptions aborted subsequent highlights.
- **Files Modified:** `pipeline/intelligent_editing.py`, `main.py`, `pipeline/backlog_quality.py`, `pipeline/publishing_worker.py`, `pipeline/dashboard.py`
- **Correction Implemented:** Added genuine `record_render_evidence()`, preserved Studio config/metadata, isolated per-highlight exceptions while propagating `Cancelled`, and enabled genuine human preview approval in `dashboard.py`.
- **Regression Test:** `V206RepairTests::test_high02_creator_studio_genuine_evidence_and_approval`.
- **Actual Testing Result:** Passed cleanly.

#### `HIGH-03` — Permanent channel deadlock on deleted visibility-mismatched remote videos
- **Confirmed Root Cause:** `verify_visibility_holds()` retained `visibility_hold = 1` forever even after confirmed remote deletion by owner.
- **Files Modified:** `pipeline/lifecycle.py`
- **Correction Implemented:** Verified channel ownership (`channels().list`), minimum deletion age (`>= 300s` propagation guard), and uploads-playlist non-contradiction before clearing holds on confirmed deletion; retained holds on all errors and unowned/recent/mismatched cases.
- **Regression Test:** `V206RepairTests::test_high03_and_high04_*` & `V206FinalAuditTests::test_sec09_10_11_*`.
- **Actual Testing Result:** Passed cleanly.

#### `HIGH-04` — Playlist assignment & cleanup timer skipped on `schedule_review_required`
- **Confirmed Root Cause:** Returned early before `playlist_assignment.enqueue` and `last_cleanup = 0`.
- **Files Modified:** `pipeline/publishing_worker.py`
- **Correction Implemented:** Executed enqueue & cleanup timer reset before checking schedule confirmation status.
- **Regression Test:** `V206RepairTests::test_high03_and_high04_visibility_hold_and_schedule_review`.
- **Actual Testing Result:** Passed.

#### `HIGH-05` — Child containment handle leaks, Creator Studio worker flags/timeouts, and `SIGTERM`/`SIGBREAK` handling
- **Confirmed Root Cause:** Job handle leak on termination error; Creator Studio lacked job containment & process-group flags; workers lacked uniform signal wakeups and daemon session guards.
- **Files Modified:** `pipeline/process_containment.py`, `pipeline/creator_jobs.py`, `pipeline/orchestrator.py`, `pipeline/orchestrator_state.py`, `pipeline/processing_worker.py`, `pipeline/publishing_worker.py`, `pipeline/source_monitor_worker.py`, `pipeline/dashboard.py`, `pipeline/master_dashboard.py`
- **Correction Implemented:** Added `close_process_job` `finally:` handle close, `install_shutdown_handlers`, interruptible `stop_event` loops, Creator Studio job containment + UTF-8 env, and `OrchestratorState` ended-session write rejection.
- **Regression Test:** `V206RepairTests::test_crit02_and_high05_*` & real subprocess `CTRL_BREAK_EVENT` test in `V206FinalAuditTests::test_sec08_real_subprocess_signal_and_daemon_state_isolation`.
- **Actual Testing Result:** Passed cleanly (`exit_code == 0`, `'stopped'` state, lock released).
- **Remaining Limitations:** Native Ubuntu `SIGTERM` test skipped on Windows (`test_v2_linux_profiles.py` POSIX checks).

#### `HIGH-06` — `KeyError` in `apply_settings` when optional config keys omitted
- **Confirmed Root Cause:** Direct indexing on `config['subtitles']` and `config['highlights_v3']`.
- **Files Modified:** `pipeline/creator_settings.py`
- **Correction Implemented:** Used `setdefault()`.
- **Regression Test:** `test_med_and_high01_*`.
- **Actual Testing Result:** Passed.

#### `HIGH-07` — Shared global logger across multiple independent `PublishingWorker` instances
- **Confirmed Root Cause:** Shared singleton logger name `"ClipForgePublishingWorker"`.
- **Files Modified:** `pipeline/publishing_worker.py`
- **Correction Implemented:** Namespaced loggers per `channel_id` and deduplicated path handlers cleanly.
- **Regression Test:** Dual worker log isolation check in `test_crit02_and_high05_*`.
- **Actual Testing Result:** Passed.

#### `HIGH-08` — `O(N^2)` historical re-fingerprinting and crash on missing historical media
- **Confirmed Root Cause:** Full re-hashing of unchanged history per upload and uncaught `FileNotFoundError` when legacy un-fingerprinted files were absent.
- **Files Modified:** `pipeline/duplicate_intelligence.py`, `pipeline/publishing_worker.py`
- **Correction Implemented:** Added `fingerprinted_hashes()`, precomputed shingle sets, preserved exact-hash matching against un-fingerprinted records, added `DuplicateIndex.assess()` returning `unfingerprinted_prior_ids`/`unfingerprinted_uploaded_ids`/`coverage_status`, and honored `duplicates.block_on_incomplete`.
- **Regression Test:** `V206RepairTests::test_high08_*` & `V206FinalAuditTests::test_sec09_10_11_*`.
- **Actual Testing Result:** Passed.

---

### Medium & Low Findings

- **`MED-01`** (`pipeline/automation_ui.py`): Blank form fallback, duration template bounds check, API lookup outside locks, closed API client, bounded backup retention (25 newest). Verified in `test_med_and_high01_*` & `test_automation_preview.py`.
- **`MED-02`** (`pipeline/master_dashboard.py`, `pipeline/dashboard.py`): Released HTTP gate before ZIP/MP4 socket streaming. Verified concurrently in `test_med_and_high01_*`.
- **`MED-03`** (`pipeline/application_lock.py`, `pipeline/lifecycle.py`, `pipeline/channel_lifecycle.py`, `pipeline/channel_profiles.py`, `pipeline/workspace_auth.py`, `pipeline/creator_jobs.py`, `main.py`, `pipeline/processing_worker.py`, `pipeline/processing_executor.py`, `pipeline/publishing_worker.py`, `pipeline/orchestrator.py`): Distinguished Win32 ancestor cloud/mount reparse points from unsafe junctions/symlinks; raised explicit `OSError` on unsupported locking errnos; anchored `lifecycle.roots()` and profile paths cleanly across Windows/POSIX and moved workspaces via `local_path()`, `resolve_config_paths()`, and `migrate_portable_paths()` without modifying external storage. Verified via `test_sec07_*` & `test_med_and_high01_*`.
- **`MED-04`** (`pipeline/youtube_schedule_status.py`, `pipeline/orchestrator.py`, `pipeline/youtube_auth.py`, `pipeline/token_store.py`, `pipeline/channel_connection.py`, `pipeline/privacy_revocation.py`, `pipeline/master_dashboard.py`, `pipeline/oauth_errors.py`): Synchronized all OAuth token operations under `.token.lock` + `inprocess_token_mutex` with identity & existence checks; dispatched periodic tasks on daemon thread guarded against post-stop writes; reduced polling quota via adaptive `1800s`/`3600s` intervals, `120s` cooldown, 6h playlist cache, `MAX_PAGES=5`, and shared response caching. Verified in `test_sec05_*`, `test_sec06_*`, & `test_youtube_schedule_status.py`.
- **`MED-05`** (`pipeline/playlist_assignment.py`, `pipeline/automation_ui.py`, `tools/configure_editing.py`, `tools/reconcile_legacy_upload.py`): Closed Google API HTTP clients in `finally:`.
- **`MED-06`** (`pipeline/process_containment.py`, `pipeline/audio_extraction.py`, `pipeline/video_editor.py`, `pipeline/creative_editor.py`, `pipeline/creator_jobs.py`, `pipeline/highlight_detection.py`, `pipeline/transcription.py`, `main.py`, `pipeline/intelligent_editing.py`, `pipeline/subtitles.py`): Workload-aware FFmpeg timeouts, streaming O(1)-RAM RMS (`< 25 MiB` peak verified via `tracemalloc` & exact `1e-5` match), Whisper 2s overlap boundary word deduplication, cached unavailable `h264_nvenc` fallback, POSIX `fc-list` sans fallback. Verified in `test_sec09_10_11_*` & `test_long_transcription.py`.
- **`MED-07`** (`tools/regenerate_backlog.py`, `tools/local_inbox.py`): Aligned `+10s` outro duration cap and added guarded `recover` mode.
- **`LOW-01` & `LOW-02`** (`README.md`, `CHANGELOG.md`, `ROADMAP.md`, `requirements.txt`, `setup_environment.py`, `tests/run_regression.py`, `tools/validate_v206_release.py`, `tools/build_release_candidate.py`): Updated version metadata (preserving `'1.2.0-alpha'` config schema compat), surfaced explicit skipped check breakdown + `--strict` mode in `run_regression.py`, and provided standalone V2.0.6 validator `tools/validate_v206_release.py`.

---

## Complete Modified & Added File List (Against V2.0.5 Baseline)

### Modified Files (50)
- `CHANGELOG.md`
- `README.md`
- `ROADMAP.md`
- `clipforge.py`
- `clipforge_accounts.py`
- `main.py`
- `pipeline/application_lock.py`
- `pipeline/audio_extraction.py`
- `pipeline/automation_ui.py`
- `pipeline/backlog_quality.py`
- `pipeline/channel_connection.py`
- `pipeline/channel_lifecycle.py`
- `pipeline/channel_profiles.py`
- `pipeline/creative_editor.py`
- `pipeline/creator_jobs.py`
- `pipeline/creator_settings.py`
- `pipeline/creator_ui.py`
- `pipeline/dashboard.py`
- `pipeline/duplicate_intelligence.py`
- `pipeline/highlight_detection.py`
- `pipeline/intelligent_editing.py`
- `pipeline/lifecycle.py`
- `pipeline/master_dashboard.py`
- `pipeline/oauth_errors.py`
- `pipeline/orchestrator.py`
- `pipeline/orchestrator_state.py`
- `pipeline/playlist_assignment.py`
- `pipeline/privacy_revocation.py`
- `pipeline/process_containment.py`
- `pipeline/processing_executor.py`
- `pipeline/processing_worker.py`
- `pipeline/publishing_worker.py`
- `pipeline/source_monitor_worker.py`
- `pipeline/subtitles.py`
- `pipeline/token_store.py`
- `pipeline/transcription.py`
- `pipeline/video_editor.py`
- `pipeline/workspace_auth.py`
- `pipeline/workspace_setup.py`
- `pipeline/youtube_auth.py`
- `pipeline/youtube_schedule_status.py`
- `pipeline/youtube_uploader.py`
- `requirements.txt`
- `setup_environment.py`
- `tests/run_regression.py`
- `tools/build_release_candidate.py`
- `tools/configure_editing.py`
- `tools/local_inbox.py`
- `tools/reconcile_legacy_upload.py`
- `tools/regenerate_backlog.py`

### Newly Added Files (5)
- `AUDIT_FIX_REPORT.md`
- `ROLLBACK.md`
- `tests/test_v206_stability_repair.py`
- `tools/install_v206_upgrade.py`
- `tools/validate_v206_release.py`

*(Root `install_v206.py` in `ClipForge_V2.0.6_Final_Verified_Upgrade.zip` is identical to `payload/tools/install_v206_upgrade.py`.)*

---

## Native Linux Verification Instructions (Remaining Host Checks)

Windows offline tests executed all cross-platform logic except Linux kernel syscalls (`0o600` file modes, `fcntl.flock` behavior on target filesystem, POSIX `SIGTERM` process group signal delivery, and real symlink tests):

```bash
cd /path/to/ClipForge
python3.11 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt tzdata
./.venv/bin/python /path/to/extracted_v206/install_v206.py --target . --dry-run
./.venv/bin/python /path/to/extracted_v206/install_v206.py --target .
./.venv/bin/python clipforge_accounts.py doctor
./.venv/bin/python tools/validate_v206_release.py --run-regression
./.venv/bin/python tests/test_v2_linux_profiles.py
./.venv/bin/python tests/test_v206_stability_repair.py
```

### Privacy & User Data Exclusion Guarantee
No private credentials, OAuth tokens, `.db`/SQLite databases, personal `config.yaml`/`sources.yaml`, runtime logs, `.venv` directories, or user media were modified, reset, or included in this maintenance update or `ClipForge_V2.0.6_Final_Verified_Upgrade.zip`.
