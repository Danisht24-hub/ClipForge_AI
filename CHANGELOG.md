# Changelog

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
