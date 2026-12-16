# ClipForge AI V2.0.6 Rollback Instructions

This upgrade package verifies the V2.0.5 baseline, holds all ClipForge application locks throughout the operation, and creates a complete verified pre-upgrade backup under `<ClipForgeDir>\_backups\v205_to_v206_<timestamp>_<id>\` before modifying any file. Private files (`config.yaml`, `sources.yaml`, `credentials/`, `database/`, `data/`, `logs/`, `output/`, `.venv/`) are never overwritten or deleted by either upgrade or rollback.

## Automated Rollback

1. Ensure all ClipForge workers, orchestrator, Creator Studio jobs, inbox tools, and dashboards targeting `<ClipForgeDir>` are stopped.
2. Run the rollback command pointing to the backup directory printed during installation (using the project Python 3.11 interpreter):

```powershell
Set-Location "<ClipForgeDir>"
.\.venv\Scripts\python.exe "<ExtractedUpgradeDir>\install_v206.py" --target "<ClipForgeDir>" --rollback "<ClipForgeDir>\_backups\v205_to_v206_<timestamp>"
```

On Ubuntu Linux:

```bash
cd "<ClipForgeDir>"
./.venv/bin/python "<ExtractedUpgradeDir>/install_v206.py" --target "<ClipForgeDir>" --rollback "<ClipForgeDir>/_backups/v205_to_v206_<timestamp>"
```

3. Verify the restored installation:

```powershell
.\.venv\Scripts\python.exe clipforge_accounts.py doctor
.\.venv\Scripts\python.exe tests/run_regression.py
```

## Safety Protections

- Acquires and holds `data/master.lock`, `data/shared_processing.lock` (plus shared `render.lock`), `data/creator_jobs/creator.lock`, `data/inbox.lock`, `data/profile_creation.lock`, and all root and profile `orchestrator.lock` / `publishing_worker.lock` files in consistent order across the full rollback operation.
- Verifies that `backup_manifest.json` belongs to `--target`, rejects path traversal, symlinks/junctions, and protected user paths, and verifies every backup file hash and exact file set before restoring a single file.
- Detects post-upgrade local modifications against recorded `post_install_sha256` hashes and refuses rollback rather than silently overwriting newer edits (pass `--force-rollback` only if you intentionally want to discard post-upgrade source edits).
- Leaves all databases, OAuth tokens, channel configs, profiles, downloaded videos, rendered clips, and analytics completely intact.
- Notes: Any new columns already added idempotently to `upload_recovery` (such as `visibility_hold`, already introduced in V2.0.5) remain harmless and backward-compatible with V2.0.5 code.
