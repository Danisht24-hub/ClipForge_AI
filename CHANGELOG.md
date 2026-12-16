# Changelog

## [2.0.6] - 2026-12-15

### Consolidated Stability, Reliability, and Performance Repair

- **Intelligent editing & quality validation (`CRIT-01`)**: Canonicalized renderer layout aliases (`face_guided_crop` -> `smart_crop`, `blurred_background_fallback` -> `blurred_background`), fixed `sample_quality` foreground strip checks for fallback blurred renders, permitted explicit human review of configured `smart_crop`/`center_crop`/`gaming_split` renders, and replaced missing-registration `StopIteration`/`TypeError` crashes with explicit validation errors.
- **Linux/POSIX stale job recovery (`CRIT-02`)**: Removed the Windows-only `os.name == 'nt'` guard on automatic stale-job recovery in `ProcessingWorker` while preserving heartbeat-lease and shared-lock safety.
- **Upload failure recovery (`CRIT-03`)**: Distinguished proven pre-upload failures (pre-request errors, pre-TCP `ServerNotFoundError`/`gaierror`/`ConnectionRefusedError`, explicit `4xx` client rejections, and `429` rate limits) from ambiguous remote outcomes (`408`/`500`/`502`/`503`/`504`, unexpected `3xx`/`2xx`, HTTP `200` without `Location`, and post-send TCP/timeout drops) so only safe pre-upload/rate-limit failures retry (`retry_wait`) while ambiguous outcomes require `reconciliation_required`.
- **Dependency bootstrap & Studio resilience (`HIGH-01`)**: Included `requirements-creator.txt` in `setup_environment.py`, verified `python_multipart` and `PIL` in `doctor()`, and lazy-imported `python_multipart` in `CreatorUI.post()`.
- **Creator Studio quality evidence & rendering resilience (`HIGH-02`)**: Added genuine rendered-clip validation (`record_render_evidence`), isolated per-highlight exceptions in `editing_v12` unattended renders while preserving cancellation, preserved Studio metadata overrides, and enabled dashboard review/approval of Studio-rendered clips.
- **Visibility hold recovery & playlist/cleanup scheduling (`HIGH-03`, `HIGH-04`)**: Distinguished confirmed remote video deletion (via authenticated destination channel ownership check + clean HTTP 200 `videos().list` response) from API/permission errors or local policy changes, and moved `playlist_assignment.enqueue` and cleanup timer reset ahead of `schedule_review_required`.
- **Containment, shutdown signals, logging & duplicate assessment (`HIGH-05..08`)**: Improved Win32 Job handle cleanup, added `SIGTERM`/`SIGBREAK` clean shutdown handlers across orchestrator/workers/dashboards, added Creator Studio subprocess UTF-8/containment/timeout bounds, guarded missing config keys in `creator_settings`, namespaced `PublishingWorker` loggers per channel/log directory, avoided `O(N^2)` re-fingerprinting when history hashes match, and handled missing historical media cleanly with incomplete-verification reporting and exact-hash fallback checks.
- **Reliability, locking, zero-cost optimizations & tools (`MED-01..07`, `LOW-01..02`)**: Synchronized OAuth token loading/refresh/saving/revocation/deletion via `.token.lock` + identity binding; cut YouTube schedule polling quota via `1800s`/`3600s` adaptive intervals, `120s` cooldown, 6h playlist caching, shared response caching, and bounded `MAX_PAGES=5`; added portable cross-OS profile path resolution & safe migration while preserving external storage; locked post-stop daemon state writes across native `SIGTERM`/`CTRL_BREAK_EVENT` shutdowns; replaced fixed `1800s` FFmpeg timeouts with workload-aware duration/size bounds; cached failed `h264_nvenc` fallbacks; deduplicated Whisper overlap words cleanly without claiming cross-subprocess model reuse; added standalone V2.0.6 release validator (`tools/validate_v206_release.py`) and hardened upgrade installer/rollback (`tools/install_v206_upgrade.py`).

## [0.5.0-alpha] - 2026-12-03

- Implemented baseline features for Phases 23-30.
- Added perceptual duplicate detection and persistent duplicate review.
- Added Windows background execution and channel profiles.
- Added local management dashboard and performance analytics.
- Added V3 multimodal highlight detection.
- Added intelligent reframing with compatibility fallback.
- Added unified application launcher and environment diagnostics.
- Passed all 17 regression suites across validation runs.
- Verified CUDA transcription, NVENC rendering, real-video clipping,
  live analytics, duplicate detection and scheduled background execution.



All notable development milestones of ClipForge AI are documented
in this file.

## [Unreleased] — Advanced local alpha (Phases 23–30)

- Persist ordered visual pHashes, audio spectral fingerprints, transcript shingles and source-time overlap; flag suspected duplicates for explicit review.
- Add isolated per-channel configuration, databases, workspaces, OAuth token paths, and upload limits.
- Add opt-in Windows Task Scheduler registration and a unified local launcher.
- Add a localhost dashboard with scoped media previews, approval/rejection, duplicate review, recorded service state and optional owned-process controls.
- Add read-only YouTube Data API metric snapshots, deltas, and channel identity checks; analytics polling is opt-in.
- Add experimental V3 audio/text/visual/lexical highlight fusion and optional face-guided horizontal reframing with blurred fallback and per-clip caption placement.
- Keep manual approval, source authorization, destination identity checks, private uploads and conservative session recovery in place.
- Extend the offline regression allowlist. Windows Task Scheduler execution, real face-tracking performance, live metrics, GPU inference and full unattended operation remain validation tasks.

## [Unreleased] — Autonomous infrastructure

- Establish and persist resumable session before transmitting media; recheck authorization before each chunk.
- Add experimental Windows kill-on-close process containment and offline publishing integration tests.
- Consolidate regression entry point under tests/; GPU inference remains a manual diagnostic.

- Added source monitoring, persistent processing jobs, isolated processing workers and orchestration (Phases 18–21).
- Added persistent upload recovery, reconciliation, and publishing handoff (Phase 22).
- Hardened queue synchronization, clip path validation, upload recovery locking and diagnostic safety.
- Local Phase 19–22 baseline: 82 checks passed. The subsequent Windows stabilization audit passed 16/16 offline suites, including publishing integration and supervised parent/child termination. Live resumable upload, full crash-window recovery, GPU inference and unattended end-to-end operation remain unverified.

## [0.3.0] - 2026-11-30

### Added

- Persistent SQLite publishing queue.
- Clip approval and rejection workflow.
- SHA-256 file-based duplicate detection.
- YouTube OAuth 2.0 authentication.
- Non-interactive authentication.
- Automatic access token refresh.
- Resumable private video uploading.
- Video file integrity verification.
- Upload status synchronization.
- Content-addressed publishing storage.
- Automated publishing worker.
- Configurable upload cooldown.
- Rolling daily upload limits.
- Continuous queue monitoring.
- Persistent worker logging.
- Network connectivity manager.
- Exponential backoff for supported pre-upload network failures.

### Improved

- Subtitle positioning below standard landscape footage.
- Automatic publishing metadata integration.
- Database connection management.
- Publishing state tracking.
- Separation of uploaded and publicly published states.

### Known Limitations

- Public publishing is not implemented.
- Interrupted upload reconciliation remains incomplete.
- Continuous network outage recovery requires further testing.
- GPU transcription performance benchmarking remains pending.
- Source monitoring is planned for a future release.

## [0.2.0]

### Added

- Unified command-line processing pipeline.
- Audio extraction.
- Faster-whisper transcription.
- Intermediate result caching.
- Multiple highlight detection implementations.
- Vertical video editing.
- Blurred-background composition.
- Animated ASS subtitles.
- NVIDIA NVENC video encoding.
- Automatic metadata generation.
- Remote video ingestion using yt-dlp.

## [0.1.0]

### Added

- Initial project structure.
- Audio and transcription experiments.
- FFmpeg video processing experiments.
- GPU encoding diagnostics.
- Initial subtitle generation.
