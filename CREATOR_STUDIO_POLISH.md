# Creator Studio polish — incremental upgrade

Install over the tested Creator Studio package, after stopping all ClipForge tasks and dashboards. The existing automation is unchanged in structure. Private configuration, databases, credentials, job outputs and the license are excluded from the manifest.

## Improvements
- Sequential visual sampling replaces repeated timestamp seeking. Nominal frame-clock samples can differ slightly, especially on variable-frame-rate inputs. Benchmark actual videos before claiming a speedup. Existing V3 detection uses this analyzer automatically.
- Live job-stage labels, stage-index bar and sanitized frame/encoding progress update every three seconds. These are stage indicators, not reliable elapsed-time percentages. The form is not reloaded while polling. Refresh the full page to update regeneration choices after completion.
- Schematic layout preview and drag-to-select facecam on local MP4 or browser-compatible upload. For YouTube, use manually specified coordinates. Preview only accesses files in the configured raw directory. Use Draw rectangle after pausing; Return to playback restores controls.
- Optional YuNet stable-corner face-region estimation for gaming; requires an existing compatible local ONNX model. This is not webcam-border detection or identity recognition. On uncertainty, the configured manual region is used. Inspect output before publishing.
- Generated brand cards fade in and out; uploaded custom outros remain supported.
- `python creator_music.py` creates three original synthesized instrumental beds in the active profile's music library. No downloads; existing same-name files are retained. Refresh the studio to select them.
- Windows Job Object cleanup explicitly requests termination before closing its handle. The earlier intermittent test needs verification on Windows; a launch-before-attachment race is not eliminated by this change.

## Validation
`python tests/run_regression.py` runs the explicit 19-suite allowlist. The new offline test covers sanitized progress, sequential frame sampling, original audio generation, missing-model fallback, and real FFmpeg outro encoding. Browser interaction, actual speed improvement, corner-face localization and Windows process containment must be checked locally. No real uploads are part of the regression.

Deferred: unrestricted natural-language interpretation, individual-clip timeline editing/regeneration, live composited video preview, and full professional dashboard redesign. Existing job-level cached regeneration remains supported. Automation and publishing safeguards remain unchanged; use only authorized content and music.
