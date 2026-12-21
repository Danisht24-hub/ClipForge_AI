# ClipForge AI

[![ClipForge AI — Make the moment count.](docs/assets/social-preview.png)](https://danisht24-hub.github.io/ClipForge_AI/)

**AI-powered desktop video clipping, local editing and authorized publishing.**

[**Website**](https://danisht24-hub.github.io/ClipForge_AI/) · [**Windows release status**](https://danisht24-hub.github.io/ClipForge_AI/download.html) · [Workflow guide](https://danisht24-hub.github.io/ClipForge_AI/guide.html) · [Website repository](https://github.com/Danisht24-hub/clipforge-ai-site) · [Releases](https://github.com/Danisht24-hub/ClipForge_AI/releases)

![Version](https://img.shields.io/badge/version-2.0.6_RC5-84e9c1)
![Python](https://img.shields.io/badge/Python-3.11-blue?logo=python)
![FFmpeg](https://img.shields.io/badge/FFmpeg-video_processing-green?logo=ffmpeg)
![CUDA](https://img.shields.io/badge/NVIDIA-CUDA-76B900?logo=nvidia)
![SQLite](https://img.shields.io/badge/SQLite-local_database-blue?logo=sqlite)
![YouTube](https://img.shields.io/badge/YouTube-Data_API_v3-red?logo=youtube)
![Status](https://img.shields.io/badge/status-private_evaluation-orange)

## What ClipForge does

| Create | Control | Publish |
| --- | --- | --- |
| Local speech transcription and candidate highlight detection | Local workspace accounts and independent channel profiles | Persistent publishing queue and scheduling controls |
| Vertical framing, captions and CPU/GPU rendering | Local previews, duplicate checks and storage management | Optional authorized YouTube connection |

**Local-first:** media, workspace settings, and processing files remain on the device. Authorized publishing and dependency/model downloads require network access. There is no hosted account or cross-device sync.

## Release status

**V2.0.6 RC5 · Windows private evaluation.** The owner has reported local installation and real CPU pipeline acceptance. The installer is unsigned and not publicly available. Fresh-machine validation, production OAuth, API-data lifecycle, licensing and signing gates remain outstanding. See [release evidence](RELEASE_EVIDENCE.txt) and [release gates](RELEASE_GATES.txt).

| Component | Status |
| --- | --- |
| Desktop candidate | Private evaluation |
| Local transcription and rendering | Tested on developer PC |
| Public informational website | Available |
| Public EXE download | Not yet available |
| Production YouTube integration | Under validation |

## Project navigation

- [System architecture](#system-architecture)
- [Technology stack](#technology-stack)
- [Development installation](#installation)
- [Usage](#usage)
- [Publishing queue](#publishing-queue)
- [Responsible use](#responsible-use)
- [Current limitations](#current-limitations)
- [License](LICENSE)

The new website uses original illustrative film artwork and a creator footage comparison, not a screenshot of the application. The source is all rights reserved; third-party components retain their applicable licenses.

---

## Developer documentation

ClipForge AI is a modular, AI-powered video processing and publishing
framework designed to transform long-form videos into short-form
vertical content.

The framework combines automated transcription, heuristic highlight
detection, animated subtitles, GPU-accelerated video rendering,
metadata generation, persistent publishing queues, and YouTube API
integration into a unified pipeline.

ClipForge AI is designed for local execution, with online connectivity
required primarily for remote video ingestion and publishing.

## Advanced local alpha (Phases 23–30)

The advanced development build adds duplicate review, isolated channel profiles,
Windows Task Scheduler helpers, a localhost dashboard, read-only YouTube
performance snapshots, experimental V3 multimodal highlight scoring and
face-guided reframing, and a unified application launcher.

```powershell
python setup_environment.py --project . --install --install-tzdata
python clipforge_accounts.py doctor
python tests/run_regression.py
python clipforge.py dashboard --allow-control
```

When installing dependencies manually into a Python 3.11 environment, install both requirement files:

```powershell
pip install -r requirements.txt -r requirements-creator.txt
```

Open `http://127.0.0.1:8765/`. No upload, download, or background task starts
merely by opening the dashboard. All existing authorization and upload switches
are preserved. See [ADVANCED_ALPHA.md](ADVANCED_ALPHA.md) for operation,
configuration, testing scope, and known limitations.

---

## Features

### Video Ingestion

- Local video file processing
- Remote video ingestion using yt-dlp
- Automatic source metadata extraction
- Configurable video resolution
- YouTube JavaScript challenge support through Deno

### AI Transcription

- Faster-whisper transcription engine
- Word-level timestamps
- CPU inference support
- NVIDIA CUDA inference support
- Configurable model size and compute precision
- Persistent transcription caching

### Highlight Detection

- Multiple highlight detection implementations
- Audio-based scoring
- Transcript-based scoring
- Content analysis
- Configurable clip duration
- Configurable highlight thresholds
- Experimental visual analysis

### Automatic Video Editing

- Vertical 1080 × 1920 output
- Original video framing preservation
- Blurred-background composition
- Animated word-by-word captions
- Active-word highlighting
- Configurable subtitle positioning
- ASS and SRT subtitle generation

### Hardware Acceleration

- NVIDIA NVENC video encoding
- CUDA-based transcription support
- CPU encoding fallback
- Configurable rendering parameters

### Metadata Generation

- Automatic clip titles
- Transcript-derived descriptions
- Category assignment
- Hashtag generation
- Source attribution
- Structured JSON metadata

### Publishing Infrastructure

- Persistent SQLite publishing queue
- Manual and automatic approval support
- SHA-256 file-based duplicate detection
- Video integrity verification
- Content-addressed publishing storage
- YouTube OAuth 2.0 authentication
- Automatic access token refresh
- Resumable YouTube uploads
- Private upload support
- Upload status tracking
- Configurable upload intervals
- Rolling daily upload limits
- Continuous publishing worker
- Pre-upload network fault handling
- Exponential connection backoff
- Persistent application logging

---

## Autonomous infrastructure (development checkpoint)

Phases 18–22 add metadata-only source monitoring, a persistent processing queue, isolated workers, a central orchestrator and persistent private-upload recovery. Automatic processing and uploading are disabled in the example configuration. Only reuse content you have permission to use; manual approval is required for the automated publishing handoff.

Inspect state with `python source_monitor.py --stats`, `python processing_queue.py stats`, `python publishing_service.py --stats`, `python upload_recovery.py list`, and `python orchestrator.py --status`. Use `python orchestrator.py --run-once` for periodic tasks. The recovery CLI requires operator confirmation for reconciliation; do not retry uncertain uploads as fresh uploads. Keep the database and session URIs private.

The offline regression audit passed 16/16 suites at the previous checkpoint, including simulated upload recovery and a Windows Job Object parent/child termination check. Live session restoration, crash-window containment and unattended end-to-end operation remain experimental. GPU inference was blocked by a missing cached model. This is not a production readiness claim.

## System Architecture

```mermaid
flowchart TD

    A[Local Video] --> C[Video Ingestion]
    B[Authorized Remote Video] --> C

    C --> D[Audio Extraction]
    D --> E[Faster Whisper Transcription]

    E --> F[Highlight Detection]
    F --> G[Vertical Video Editor]

    G --> H[Animated Subtitles]
    H --> I[GPU / CPU Video Rendering]

    I --> J[Metadata Generation]

    J --> K[SQLite Publishing Queue]

    K --> L{Approval and Eligibility}

    L -->|Approved| M[Publishing Worker]
    L -->|Pending| K

    M --> N[File Integrity Verification]
    N --> O[Publishing Storage]

    O --> P[Network Verification]
    P --> Q[YouTube OAuth Authentication]

    Q --> R[Resumable Upload]

    R --> S[YouTube]
    R --> T[Database Status Update]
```

---

## Project Structure

```text
ClipForge-AI/
│
├── pipeline/
│   ├── __init__.py
│   ├── audio_extraction.py
│   ├── transcription.py
│   ├── content_analysis.py
│   ├── highlight_detection.py
│   ├── highlight_detection_v2.py
│   ├── visual_analysis.py
│   ├── vertical_layout.py
│   ├── subtitles.py
│   ├── video_editor.py
│   ├── video_ingestion.py
│   ├── metadata_generator.py
│   ├── publishing_queue.py
│   ├── publishing_storage.py
│   ├── publishing_worker.py
│   ├── network_manager.py
│   ├── youtube_auth.py
│   └── youtube_uploader.py
│
├── main.py
├── publishing_worker.py
│
├── config.example.yaml
├── requirements.txt
├── README.md
├── ROADMAP.md
├── CHANGELOG.md
├── LICENSE
└── .gitignore
```

Runtime directories such as downloaded media, credentials, models,
databases, generated videos, and logs are excluded from version control.

---

## Technology Stack

| Component | Technology |
|---|---|
| Programming language | Python |
| AI transcription | Faster-whisper |
| Inference engine | CTranslate2 |
| Video processing | FFmpeg |
| Computer vision | OpenCV |
| Audio analysis | Librosa |
| GPU computing | NVIDIA CUDA |
| Deep learning runtime | cuDNN |
| Hardware encoding | NVIDIA NVENC |
| Video ingestion | yt-dlp |
| JavaScript runtime | Deno |
| Persistent storage | SQLite |
| Authentication | OAuth 2.0 |
| Publishing | YouTube Data API v3 |
| Configuration | YAML |

---

## Installation

### Prerequisites

- Python 3.11 (development environment tested)
- Git
- FFmpeg
- Deno for supported YouTube extraction workflows
- Internet access for initial model downloads
- NVIDIA GPU optional

For GPU transcription, compatible NVIDIA drivers, CUDA 12
runtime libraries, and cuDNN 9 are required.

### Clone the Repository

```bash
git clone <repository-url>
cd ClipForge-AI
```

### Create a Virtual Environment

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### Install Python Dependencies

```bash
python -m pip install -r requirements.txt
```

### Configure the Application

```powershell
Copy-Item config.example.yaml config.yaml
```

Modify `config.yaml` according to your hardware and preferences.

### Verify FFmpeg

```bash
ffmpeg -version
ffprobe -version
```

### Verify Deno

```bash
deno --version
```

---

## GPU Configuration

ClipForge AI supports NVIDIA GPU acceleration for transcription
and video encoding.

### CPU Transcription

```yaml
transcription:
  model: small
  device: cpu
  compute_type: int8
```

### GPU Transcription

```yaml
transcription:
  model: small
  device: cuda
  compute_type: int8_float16
```

Verify the required CUDA and cuDNN runtime libraries before
enabling GPU inference.

On Windows:

```powershell
where.exe cublas64_12.dll
where.exe cublasLt64_12.dll
where.exe cudnn64_9.dll
```

Run the GPU diagnostic script:

```bash
python tests/test_gpu.py
```

NVENC encoding and CUDA transcription are separate acceleration
mechanisms and should be verified independently.

---

## Usage

### Generate Shorts From a Local Video

```bash
python main.py --input "data/raw/video.mp4"
```

### Specify Content Category

```bash
python main.py --input "data/raw/video.mp4" --category podcast
```

### Specify Maximum Number of Clips

```bash
python main.py --input "data/raw/video.mp4" --max-clips 5
```

### Select Highlight Detection Algorithm

```bash
python main.py --input "data/raw/video.mp4" --detector v2
```

### Process an Authorized Remote Video

```bash
python main.py --url "AUTHORIZED_VIDEO_URL" --category general
```

### Regenerate Intermediate Results

```bash
python main.py --input "data/raw/video.mp4" --force
```

The force option bypasses cached intermediate results.

Avoid overwriting files that are already registered in the
publishing queue.

---

## Publishing Queue

Generated clips can be registered in a persistent SQLite database.

### Queue Statistics

```bash
python tests/test_queue.py --stats
```

### List Queued Videos

```bash
python tests/test_queue.py --list
```

### Approve a Clip

```bash
python tests/test_queue.py --approve 1
```

### Reject a Clip

```bash
python tests/test_queue.py --reject 1
```

### List Approved Clips

```bash
python tests/test_queue.py --list --status approved
```

### Queue Lifecycle

```mermaid
stateDiagram-v2

    [*] --> pending_review

    pending_review --> approved
    pending_review --> rejected

    approved --> rejected
    approved --> uploading

    uploading --> uploaded
    uploading --> failed

    uploaded --> published
```

The published state is reserved for confirmed public publication.
The current uploader performs private uploads only.

---

## YouTube API Configuration

YouTube publishing requires a Google Cloud project with the
YouTube Data API v3 enabled.

1. Create a Google Cloud project.
2. Enable YouTube Data API v3.
3. Configure Google Auth Platform.
4. Add the authorized Google account as a test user if applicable.
5. Create a Desktop OAuth client.
6. Download the OAuth client credentials.
7. Save the credentials locally as:

```text
credentials/client_secrets.json
```

Run the authentication script:

```bash
python tests/test_youtube_auth.py
```

Verify unattended authentication:

```bash
python tests/test_youtube_auth.py --non-interactive
```

Authentication tokens are generated locally and must never be
committed to version control.

OAuth testing-mode authorizations may require periodic
reauthorization.

---

## Manual Upload Testing

Perform a dry run:

```bash
python tests/test_youtube_upload.py --id 1
```

The diagnostic is dry-run only. The publishing service selects an eligible approved clip (not necessarily queue ID 1). Keep auto-upload disabled until validation is complete:

```bash
python publishing_service.py --stats
```

---

## Automated Publishing Worker

The publishing worker automatically selects approved videos,
verifies file integrity, checks upload limits, and uploads eligible
videos to YouTube.

### Dry Run

```bash
python publishing_worker.py --run-once
```

### Single Upload Execution

```bash
python publishing_worker.py --run-once --execute
```

### Continuous Operation

```bash
python publishing_worker.py --continuous --execute
```

Automatic uploading must be explicitly enabled in the local
configuration.

```yaml
publishing:
  auto_approve: false
  auto_upload: true
  max_uploads_per_day: 3
  upload_interval_hours: 4
  check_interval_seconds: 60
```

The connected YouTube channel should also be explicitly configured
before enabling automatic uploads.

Only approved clips are eligible for publishing.

---

## Network Fault Handling

ClipForge AI includes pre-upload connectivity checks and
exponential backoff for supported network failures.

The network manager monitors connectivity to the relevant Google
API endpoints.

Test connectivity using:

```bash
python tests/test_network.py
```

The continuous worker is designed to retry temporary connection
failures while avoiding automatic retries of uploads with
uncertain completion status.

---

## Development Environment

Initial development and testing have been performed using:

- Windows
- Python 3.11.9 (verified development environment)
- NVIDIA GeForce RTX 2050
- FFmpeg with NVENC support
- CUDA Toolkit 12.8
- cuDNN 9

Cross-platform compatibility and clean-environment installation
testing are planned for future releases.

---

## Current Limitations

ClipForge AI is currently an alpha-stage project.

- Highlight selection is primarily heuristic.
- Metadata source monitoring is implemented; unattended end-to-end processing remains unverified.
- Public video publishing is not yet implemented.
- Experimental perceptual, audio, transcript, and source-overlap fingerprints can flag near duplicates. They do not establish semantic equivalence or guarantee duplicate-free publishing.
- Persistent local upload recovery is implemented; live interrupted YouTube uploads remain unverified.
- Automated outage recovery requires additional integration testing.
- One publishing worker per isolated channel profile is supported; cross-profile scheduling and resource arbitration are not yet implemented.
- GPU inference performance requires further benchmarking.
- Publishing storage currently archives videos before uploading,
  rather than at initial queue registration.
- The local dashboard is available; it is not a remote, multi-user, or production management service.

---

## Responsible Use

ClipForge AI is intended for processing content that the operator
owns or has permission to download, modify, and redistribute.

Source attribution alone does not grant redistribution rights.

Users are responsible for compliance with applicable copyright law,
platform terms, API policies, and content publishing requirements.

The framework does not grant permission to reuse third-party content.

---

## Roadmap

The core and autonomous infrastructure and advanced alpha features have
implementations. Remaining milestones include live authorized end-to-end
validation, long-running Windows operation, model/runtime verification, stronger
semantic analysis and editing, and production hardening.

See [ROADMAP.md](ROADMAP.md) for detailed development plans.

---

## License

The original ClipForge AI source code is all rights reserved. Third-party components retain their applicable licenses; see the repository notice. No general reuse permission is asserted.

See [LICENSE](LICENSE) for details.

---

## Author

Developed by Danish Thakur.

ClipForge AI is an independent engineering project exploring
artificial intelligence, GPU-accelerated multimedia processing,
and automated content publishing infrastructure.
## Offline regression audit

From the repository root in the activated virtual environment: `python tests/run_regression.py`. Manual diagnostics (including GPU and live API checks) are excluded. The allowlist includes the consolidated Phase 23–30 synthetic-media and localhost checks. Windows Job Object containment is experimental; startup attachment has a small race before containment is established. Automatic processing and uploading should remain disabled until integration validation is complete.


## Advanced Alpha Validation

Validated on Windows with Python 3.11.9 and NVIDIA RTX 2050:

- All 17 regression suites passed across the latest test runs.
- CUDA Whisper Small inference successfully executed.
- NVENC vertical video rendering successfully executed.
- V3 highlight detection generated two reviewed clips from a five-minute video.
- Real-world perceptual duplicate detection successfully identified redundant clips.
- Live YouTube OAuth refresh and analytics retrieval succeeded.
- Local dashboard and publishing review controls verified.
- Windows Task Scheduler background execution verified.
- No remaining supervised processes observed after scheduled task termination.
- Production SQLite database integrity checks passed.

Remaining limitations include live interrupted-upload recovery,
face-guided cropping on the installed OpenCV build, graceful
scheduled-task shutdown, and fully unattended authorized
source-to-upload operation.

Automatic processing and uploading remain disabled by default.

## RC5 private candidate status (21 December 2026)

This source revision includes the V2.0.6 reliability, local workspace and
installer workflow updates. The owner reported native Windows installer
extraction and prior real CPU transcription/render acceptance; 66 Linux
regression suites completed with zero failures and five skipped checks.
The desktop distribution remains a **private** local-file candidate.
Production OAuth, API-data retention and deletion, application and third-party
licensing, signing, fresh-device validation and public hosting remain gates.
See `RELEASE_GATES.txt` and `RELEASE_EVIDENCE.txt`. The static
`website_preview/` has deliberately no public EXE download. Do not add active
workspaces, credentials, configs, user videos, installer binaries or generated
release folders to Git. Do not alter the application guards to force readiness.
