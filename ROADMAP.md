# ClipForge AI — Development Roadmap

## Maintenance baseline: v2.0.6 (Consolidated Stability & Performance Repair)

Status: Local / Private Development Maintenance Build (Not approved for unattended public distribution; `public_release_ready: false`)

## Part I — Core Infrastructure

- [x] Local video ingestion
- [x] Remote video ingestion
- [x] Audio extraction
- [x] Faster-whisper transcription
- [x] Multiple highlight detection implementations
- [x] Audio and transcript analysis
- [x] Experimental visual analysis
- [x] Vertical video composition
- [x] Blurred-background rendering
- [x] Animated word-level subtitles
- [x] NVIDIA NVENC encoding
- [x] Metadata generation
- [x] Persistent SQLite publishing queue
- [x] File integrity verification
- [x] File-based duplicate detection
- [x] YouTube OAuth authentication
- [x] Automatic access token refresh
- [x] Private YouTube upload
- [x] Publishing storage
- [x] Continuous publishing worker
- [x] Pre-upload network fault handling
- [ ] Controlled network outage recovery testing
- [ ] GPU transcription performance benchmarking

## Part II — Autonomous Infrastructure

Phases 18–22 have implementations in the development branch and local component tests. Remaining unchecked items indicate integration or production validation, not necessarily absent code. The advanced alpha adds baseline implementations across Phases 23–30; unchecked items represent future capabilities or validation, not a claim of production completion.

### Phase 18 — Source Monitoring

- [ ] Configurable source registry
- [ ] Authorized source channel monitoring
- [ ] New video detection
- [ ] Source metadata tracking
- [ ] Source-level duplicate prevention

### Phase 19 — Persistent Processing Jobs

- [ ] SQLite processing job queue
- [ ] Persistent job states
- [ ] Processing history
- [ ] Failed job recovery
- [ ] Priority scheduling

### Phase 20 — Automatic Processing Worker

- [ ] Automatic ingestion
- [ ] Automatic transcription
- [ ] Automatic highlight detection
- [ ] Automatic clip generation
- [ ] Publishing queue integration

### Phase 21 — Central Orchestration

- [ ] Unified application orchestrator
- [ ] Coordinated worker execution
- [ ] Graceful shutdown
- [ ] Resource management
- [ ] Centralized logging

### Phase 22 — Upload Reliability

- [ ] Persistent resumable upload sessions
- [ ] Interrupted upload reconciliation
- [ ] Safe retry mechanisms
- [ ] Dedicated upload timestamps
- [ ] Upload-time integrity checks

### Phase 23 — Duplicate Intelligence

- [x] Source timestamp overlap, ordered frame pHash, transcript shingle and spectral audio comparisons
- [x] Persistent duplicate review and cross-render synthetic test
- [ ] Large-library scalability and threshold calibration on representative content
- [ ] Semantic duplicate detection across heavily edited or rearranged content

## Part III — Advanced Features

### Phase 24 — Background Operation

- [x] Windows Task Scheduler helper with optional user-logon trigger
- [x] Existing orchestrator process supervision and containment
- [ ] Real Task Scheduler installation, restart and long-running validation on Windows

### Phase 25 — Multi-Channel Publishing

- [x] Isolated channel profiles, databases, sources, OAuth token paths and upload limits
- [ ] Live validation of multiple separately authorized destination accounts
- [ ] Shared resource arbitration and centralized cross-channel scheduling

### Phase 26 — Dashboard

- [x] Local processing and publishing status, media previews, manual decisions, duplicate review
- [x] Optional dashboard-owned process controls and free-disk display
- [ ] Configuration editor, advanced hardware monitoring, remote authenticated access

### Phase 27 — Performance Analytics

- [x] Read-only Data API counter snapshots, view deltas, interaction-rate proxy and dashboard display
- [ ] Live analytics validation; retention/watch-time via YouTube Analytics API
- [ ] Feedback-driven model optimization

### Phase 28 — Advanced Highlight Detection

- [x] Experimental V3 fusion of V2 content/audio score, visual motion and lexical distinctiveness
- [x] Existing boundary adjustment and candidate overlap suppression retained
- [ ] Embedding/LLM semantic understanding, stronger narrative completeness and benchmark evaluation

### Phase 29 — Intelligent Editing

- [x] Optional face-guided interpolated crop, blurred-background fallback, per-clip caption placement
- [ ] Multi-speaker diarization, scene-aware tracking, adaptive caption styles and real-footage validation

### Phase 30 — Autonomous Operation

- [x] Unified local launcher, configuration doctor, dashboard and regression allowlist
- [x] Existing manual approval, authorization checks, private uploading and recovery safeguards preserved
- [ ] Authorized live end-to-end processing/upload recovery, GPU inference, long-run and production readiness tests
