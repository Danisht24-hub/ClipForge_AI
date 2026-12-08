# Persistent Linux CPU deployment template

Use a Linux VM/container host you control with sufficient RAM, CPU, disk and persistent filesystem. A free VM may be unavailable, may be reclaimed, and may not meet throughput. This package does not create or reserve a VM or promise free 24/7 service. Do not expose the dashboard to the internet. Use SSH tunnelling; the app only binds loopback and requires exact Host/CSRF for controls. Do not use ephemeral/serverless storage or short-lived functions for FFmpeg workers/SQLite.

## Fresh test installation (not an existing active destination)

On Linux, put the verified application files in `/opt/clipforge`, run as a non-root user, use the same ownership for all files. Copy `config.example.yaml` to `config.yaml` and `sources.example.yaml` to `sources.yaml` **only for a fresh isolated test**. Never overwrite the working config. Install Docker Engine and Compose on the VM using its official instructions. From the project root:

```
export CLIPFORGE_UID=$(id -u) CLIPFORGE_GID=$(id -g)
mkdir -p data/cloud-home models
chmod 700 data/cloud-home
# Build only dependencies; no secrets or generated media included in context.
docker compose -f deployment/compose.yaml build
# Fetch authorized Whisper model on the VM; runtime transcription uses local cache.
docker compose -f deployment/compose.yaml run --rm clipforge python -c "from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8', download_root='models')"
docker compose -f deployment/compose.yaml run --rm clipforge python tools/configure_editing.py --cpu --pause
docker compose -f deployment/compose.yaml run --rm clipforge python clipforge.py doctor
docker compose -f deployment/compose.yaml run --rm clipforge python tests/run_regression.py
docker compose -f deployment/compose.yaml up -d
```

The compose service uses Linux host networking so loopback port 8772 and profile dashboard ports 8773+ remain accessible only locally. Do not open inbound HTTP ports. From the client:

```
ssh -L 8772:127.0.0.1:8772 -L 8773:127.0.0.1:8773 -L 8774:127.0.0.1:8774 YOUR_VM_USER@YOUR_VM_HOST
```

Open `http://127.0.0.1:8772/` locally. Keep all uploads paused until actual CPU benchmark and private upload verification. CPU profile creation uses the default profile transcription/video settings. If adding profiles created on Windows, explicitly set CPU per profile and rebase Windows paths before startup. FFmpeg/Whisper can be slow; benchmark on representative authorized 20–30 minute input and calculate production capacity, not just upload speed. Manage CPU/RAM and 30GiB shared media budget, available disk, logs, quota and retention. OAuth browser flow on a remote VM requires a separately arranged local callback/token migration; do not expose credential endpoints. Use your authorized channel-specific token securely and verify destination on the VM. Never copy an uploader token to another channel profile.

## Existing Windows installation migration — safety blocker

Stop all source/processing/publishing workers and close dashboards. Back up the entire local persistent state (config/sources/profile files, databases including any WAL state after orderly stop, fingerprints, raw/queued media, archives, result manifests, credential tokens, model cache). Preserve existing YouTube upload history and reservations. Windows absolute paths are embedded in configuration, SQLite and JSON job manifests; blindly copying those files to `/app` is not portable. This release deliberately does not rewrite historical state automatically. A verified migration/rebase is required before enabling an existing destination on the VM. Never run two independent orchestrators against the same destination. Do not claim the VM is live until it passes doctor, offline regression, real processing, identity verification and a private upload. Actual VM allocation, setup and testing are not done by this package.

The native systemd template `clipforge-master.service.example` is an alternative to Compose; choose one supervisor, not both. `docker compose -f deployment/compose.yaml down` stops the service without deleting bind-mounted data; confirmed YouTube schedules remain active. Backup persistent data regularly. The pinned dependencies are inherited from the Windows project and require verification on the selected VM architecture; if a pin has no Linux wheel, resolve it with a tested requirements variant rather than blindly loosening production dependencies.
