# ClipForge Creator Studio (v0.6 development extension)

This patch adds a separate Custom Clipping Studio to the existing dashboard. Existing automation, databases, local configuration and license are preserved. Stop the dashboard and all workers before installation. Install the additional dependencies in `requirements-creator.txt` in the existing virtual environment.

## Usage

Launch `python clipforge.py dashboard --allow-control` and visit `http://127.0.0.1:8765/studio`. Select a local file, upload a video (request limit 512 MB), or enter a YouTube video URL. Confirm actual reuse rights. Select category, layout, objective, durations, captions and optional assets. Press Generate clips. Refresh jobs to check progress and play the output. Worker logs are in `data/creator_jobs/<profile>/<job-id>/worker.log`. Use Regenerate from completed job to reuse cached transcription with changed editing settings; the original output is preserved.

Gaming split uses a manually specified normalized facecam rectangle (x,y,width,height), with the full source below. Podcast uses blurred framing. Vlogs can use smart crop: an existing YuNet ONNX model under models/ (or layout.yunet_model), then Haar if available, otherwise blurred fallback. Automatic category and instruction parsing are keyword-based. No general-purpose language model is included.

Upload licensed music and select it, or select automatic music from your library. Music is looped, faded and ducked under speech. Create a brand kit with display name, optional profile picture and CTA, or upload a custom outro up to 10 seconds. Generated brand cards are static, not animated. Outro duration is added to the selected content duration. Music and brand assets are profile-scoped.

Custom jobs run one at a time and cannot run while the same profile's orchestrator holds its lock. Stop automation before a custom render and restart it afterward if needed. Select queue registration only when desired; new clips remain pending review. Existing publishing authorization rules still apply; custom local or unregistered sources may be blocked from upload even if approved. No safety switches are automatically enabled.

## Optional automation presets

Add to the existing local YAML only if wanted; no changes are required to keep the current automation behavior. Example:

```yaml
creator_templates:
  podcast:
    layout: blurred_background
    objective: informative
    min_duration: 20
    max_duration: 45
creator_source_templates:
  your_authorized_source_id:
    layout: gaming_split
    facecam: [0.02, 0.02, 0.28, 0.28]
    objective: funny
```

For automated presets, specify local asset paths explicitly if using music, brand JSON or an outro. Studio asset choices are resolved separately. Do not configure a source without actual reuse rights.

## Validation

`python tests/run_regression.py` runs the offline allowlist, including `test_creator_studio.py`. Creator tests exercised FFmpeg split-screen and crop, audio mixing, brand card generation, job isolation, cached-transcript regeneration, browser upload, and CSRF checks in a Linux test environment. Windows integration, live YouTube downloads, real YuNet tracking and unattended publishing remain unverified for this patch.
