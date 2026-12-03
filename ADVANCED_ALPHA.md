# ClipForge AI — Advanced local alpha

This development patch builds on the stabilized v0.4.0-alpha branch. It adds working baseline features for Phases 23–30 without changing existing upload or source-reuse permissions. It does not assert production readiness, a new release version, or a successful live YouTube upload.

## Install and verify

Use the supplied patch installer from an extracted temporary directory and point it at the ClipForge_AI project root. It checks the uploaded baseline (allowing LF/CRLF differences), backs up replaced files under the ignored `logs/` directory, and refuses unrecognized local edits. Stop the orchestrator and workers first. Existing databases, media, credentials, license and `sources.yaml` are not overwritten. `python clipforge.py configure` only appends missing optional feature settings to the local config; existing switches are preserved. The default added setting enables conservative duplicate review, not uploading.

From the activated virtual environment in the project root:

```powershell
python clipforge.py configure
python clipforge.py doctor
python tests/run_regression.py
```

The 17-suite allowlist excludes real uploads, remote ingestion, account authorization and manual GPU diagnostics. It uses generated media and temporary databases for the new suite. FFmpeg must include libx264 and libass, and OpenCV must support decoding the synthetic MP4 fixtures. The Windows-specific containment test reports platform skips; the publishing integration tests require installed Google API dependencies but do not contact YouTube.

## Local application and dashboard

```powershell
python clipforge.py dashboard --allow-control
```

Open `http://127.0.0.1:8765/`. Use Refresh to get current database state. The dashboard shows up to 100 recent clips/jobs, queue statistics, available MP4 previews, duplicate evidence, free disk, and collected analytics. Approve/reject and acknowledge suspected duplicates separately. The service state is a persisted snapshot, not a live PID check. Start/stop controls work only with a dashboard-owned orchestrator; an already-running external orchestrator remains under its original operator's control. Starting requires an enabled orchestrator configuration and a fresh dashboard session if that configuration changed. A stopped dashboard attempts to stop its own child. No automatic service starts on opening the dashboard. Do not expose the server to the LAN, internet, a tunnel or untrusted local users. It is loopback-only with host/origin and form-token checks, not a multi-user authenticated platform.

```powershell
python clipforge.py status
python clipforge.py run --execute
```

`run --execute` starts the configured orchestrator in the foreground and honors the existing safety flags. Stop with Ctrl+C. Do not run a second orchestrator for the same profile.

## Phase 23 — Duplicate intelligence

`duplicates.enabled: true` activates persistent fingerprinting during publishing handoff and review checks before the publishing worker can contact YouTube. Exact per-channel SHA-256 registration remains unchanged. For old clips, run:

```powershell
python duplicate_review.py scan
python duplicate_review.py list
python duplicate_review.py review 2 --confirm
```

Review compares earlier queued clips from the same logical channel. Evidence includes source overlap, aligned pHashes, spectral audio similarity and transcript shingles when metadata exists. It flags potential matches rather than silently deleting or approving clips. Missing/corrupt prior files cause a conservative assessment error until the source or archived copy is restored (or the operator explicitly changes the configuration). Prior rejected clips are excluded. A review is invalidated if fingerprint or match evidence changes. No video upload or deletion is performed by these commands. Thresholds are initial heuristics, not calibrated classifiers; substantial cropping, time shifts, static scenes, reordering or noisy audio can defeat or falsely trigger them. Older queue records may lack transcript/time metadata. Comparison is linear per assessment, and the full backlog can be slow on large libraries. Profiles do not share fingerprint databases.

## Phase 24 — Windows background operation

Use the current-user Task Scheduler helper only after verifying the configured orchestrator. The task uses the project virtual environment and works in the logged-on user's session, not as a privileged Windows service.

```powershell
.\background.ps1 -Action install
.\background.ps1 -Action start
.\background.ps1 -Action status
.\background.ps1 -Action stop
.\background.ps1 -Action remove
```

`-AtLogon` is an explicit optional install flag for future logon-triggered starts; it does not run a task immediately. `-Profile mychannel` selects an isolated profile. The helper is not registered by installation. If script execution policy or Task Scheduler permissions block registration, resolve those locally rather than changing global security policy. Logs go to the profile's orchestrator log directory. Stopping from Task Scheduler may be abrupt; preserve queue recovery safeguards and inspect state before retrying interrupted jobs. Actual Task Scheduler integration remains unverified on the target machine.

## Phase 25 — Channel profiles

```powershell
python channel_profiles.py create mychannel YOUR_UC_CHANNEL_ID --max-per-day 3 --interval-hours 4
python channel_profiles.py list
```

Profiles are opt-in and stored under ignored `data/profiles/<name>/`. They have separate sources, databases, workspaces, output paths, publishing locks, credentials and upload limits. Their processing, upload and orchestrator switches start disabled, with an empty source registry configuration. Use a real destination channel ID (UC followed by 22 characters), and distinct channels. The profile's OAuth client JSON belongs at `credentials/profiles/mychannel/client_secrets.json`; do not commit this directory. To explicitly authorize that destination, run `python channel_profiles.py auth mychannel`; a mismatched channel is rejected. Start a profile dashboard on its own port:

```powershell
python clipforge.py --config data/profiles/mychannel/config.yaml dashboard --port 8766 --allow-control
```

All paths are initialized relative to the project root and resolved for each profile. A profile does not automatically inherit reuse permissions from the default source list. Each worker instance controls its own quota and runtime; avoid simultaneous resource-intensive processing on one GPU. The implementation does not coordinate a shared processing queue or global GPU scheduler across profiles.

## Phase 27 — Performance snapshots

```powershell
python analytics.py --stats
python analytics.py --fetch
```

`--fetch` is an explicit read-only API call with the configured authenticated destination; it never uploads or changes privacy. It skips videos from mismatched channels. Counters are persisted in the publishing database and displayed in the dashboard. Interaction rate is (likes + comments) / views, not a watch-time or audience-retention metric. Zero views or absent fields may yield unavailable results. To poll periodically, explicitly enable both `analytics.enabled` and `orchestrator.services.analytics` in the selected configuration (minimum interval 300 seconds). Polling shares the publishing lock to avoid simultaneous OAuth refresh; it may defer while an upload is active. Live data collection remains unverified.

## Phases 28–29 — Experimental intelligence

For an existing local video that you own or have permission to process:

```powershell
python main.py --input "data/raw/authorized_video.mp4" --detector v3 --force
```

V3 retains the V2 content/audio scoring and boundary/overlap logic, then blends visual activity and lexical distinctiveness. It is not a neural semantic embedding model. Sources can explicitly select `detector: v3` in their authorized configuration. Visual sampling is bounded; when unavailable, the detector uses existing text/audio features. The original default detector is unchanged.

Set `layout.mode: smart_crop` in the local configuration to opt into face-guided reframing. The detector uses OpenCV frontal-face geometry, not identity recognition or diarization. Reliable single-face observations produce an interpolated crop; no face or ambiguous/multiple faces fall back to the existing blurred layout. Optional per-clip caption placement uses a median face location. ASS files now remain beside their job's rendered clips in a `subtitles/` directory, avoiding cross-job collisions. The original blurred layout remains the default.

## Final safety and verification boundaries

Keep `publishing.auto_approve` and `publishing.auto_upload` false while validating, and retain the source authorization requirements. A duplicate acknowledgment or queue approval is not permission to reuse content. Enable automated processing only for independently verified rights; authenticate and verify the intended destination before any real private upload. Public publishing is not implemented. Live interrupted uploads, live analytics, actual Windows Task Scheduler operation, real face-guided footage performance, GPU inference and long-running unattended end-to-end operation require separate authorized validation. The alpha does not train a feedback model or claim production reliability. No additional license has been selected.
