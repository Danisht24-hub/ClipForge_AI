# Changelog

All notable development milestones of ClipForge AI are documented
in this file.

## [Unreleased] — Autonomous infrastructure

- Added source monitoring, persistent processing jobs, isolated processing workers and orchestration (Phases 18–21).
- Added persistent upload recovery, reconciliation, and publishing handoff (Phase 22).
- Hardened queue synchronization, clip path validation, upload recovery locking and diagnostic safety.
- Local Phase 19–22 baseline: 82 reported checks passed before stabilization. Live resumable upload, Windows process-tree crash recovery, GPU inference and unattended end-to-end operation remain unverified.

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