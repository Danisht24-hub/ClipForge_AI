"""Provision a separate local installation directory without copying live user data."""
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from pipeline.workspace_auth import ACCOUNT_FILE, NAME, account_record, inside, new_account, no_links, validate_config_paths

# Explicit public v1.6.2 source tree plus subsequent known upgrade modules.
# Never enumerate a user's data, credentials, config.yaml, or arbitrary assets.
ROOT_FILES = '''LICENSE analytics.py background_runner.py channel_profiles.py clipforge.py
config.example.yaml creator_music.py dashboard.py duplicate_review.py main.py orchestrator.py
processing_queue.py processing_worker.py publishing_service.py publishing_worker.py
requirements.txt source_monitor.py upload_recovery.py clipforge_accounts.py requirements-creator.txt'''.split()
PIPELINE_FILES = '''__init__ analytics application_lock audio_extraction automation_policy automation_ui
backfill backlog_quality channel_connection channel_details channel_lifecycle channel_profiles
content_analysis continuous_flow creative_editor creator_brand creator_edit creator_jobs
creator_pro_ui creator_progress creator_settings creator_tracking creator_ui dashboard dashboard_ux
duplicate_intelligence encoding_recovery highlight_detection highlight_detection_v2 highlight_detection_v3
intelligent_editing lifecycle master_dashboard media_retention merge_recovery metadata_generator
metadata_verifier music_library network_manager oauth_errors orchestrator orchestrator_state
playlist_assignment preview_media privacy_controls process_containment processing_checkpoint
processing_executor processing_queue processing_scheduler processing_worker publishing_authorization
publishing_handoff publishing_queue publishing_storage publishing_worker replacement_provenance
shared_source_library smart_reframe source_config source_errors source_monitor source_monitor_worker
source_registry source_retry source_transfer storage_planning subtitles transcription upload_recovery
vertical_layout video_editor video_ingestion visual_analysis youtube_auth youtube_discovery
youtube_schedule_status youtube_uploader token_store privacy_consent local_source_policy
privacy_revocation api_data_retention compliance_maintenance release_readiness workspace_auth workspace_setup workspace_management ui_theme release_guard'''.split()
REQUIRED = tuple(ROOT_FILES + ['pipeline/' + name + '.py' for name in PIPELINE_FILES] + ['tools/local_inbox.py'])
# Verified public git blob for config.example.yaml at the tagged checkpoint.
TEMPLATE_BLOB = '95e24984e9f594cd1fa6458ef63303e89a81b9d3'
CATALOG_BLOB = 'c14671caebd817830382aaac87bd02617edf7ddd'
BUILTIN_AUDIO = ('cf_original_daybreak.mp3','cf_original_neon_stride.mp3','cf_original_open_horizon.mp3',
                 'cf_original_pixel_pulse.mp3','cf_original_quiet_orbit.mp3','cf_original_soft_focus.mp3')


def blob_hash(data):
    return hashlib.sha1(('blob %d\0' % len(data)).encode('ascii') + data).hexdigest()


def read_public_template(source):
    import yaml
    p = inside(source, 'config.example.yaml')
    raw = p.read_bytes()
    data = raw.replace(b'\r\n', b'\n')
    if blob_hash(raw) != TEMPLATE_BLOB and blob_hash(data) != TEMPLATE_BLOB:
        raise ValueError('Example configuration differs from the verified public v1.6.2 template. Do not copy live settings into a new workspace.')
    if blob_hash(raw) == TEMPLATE_BLOB: data = raw
    cfg = yaml.safe_load(data)
    if not isinstance(cfg, dict):
        raise ValueError('Invalid public example template')
    return data, cfg


def provision(source, parent, name, password, tz, *, min_free_bytes=20 * 1024**3):
    source = no_links(source)
    parent = no_links(parent)
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError('Invalid workspace name')
    # Windows reserved device names can be troublesome even as directory names.
    target = parent / ('clipforge-' + name)
    if target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError('Choose a storage location outside the existing project')
    if target.exists() or target.is_symlink():
        raise ValueError('Workspace already exists; launch it instead of overwriting it')
    if not parent.is_dir():
        raise ValueError('Choose an existing, private writable parent directory')
    if any((p/ACCOUNT_FILE).exists() or (p/ACCOUNT_FILE).is_symlink() for p in (parent,*parent.parents)):
        raise ValueError('Choose storage outside all registered workspaces')
    if account_record(source) is not None:
        raise ValueError('Provision from the original installed project, not a user workspace')
    if shutil.disk_usage(parent).free < min_free_bytes:
        raise ValueError('Less than 20 GiB free on the selected drive; choose another location')
    record = new_account(name, password, tz)
    template, cfg = read_public_template(source)
    validate_config_paths(target, cfg)
    for rel in REQUIRED:
        if not inside(source, rel).is_file():
            raise ValueError('Required installed source is missing: ' + rel)
    # Build beside the destination so the final rename remains on the same drive.
    temporary = Path(tempfile.mkdtemp(prefix='.clipforge-setup-', dir=parent))
    try:
        for rel in REQUIRED:
            src = inside(source, rel)
            dst = temporary / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            data = template if rel == 'config.example.yaml' else src.read_bytes()
            if rel.endswith('.py'):
                compile(data, rel, 'exec')
            dst.write_bytes(data)
        from pipeline.release_guard import MARKER, MARKER_TEXT
        (temporary / MARKER).write_text(MARKER_TEXT, encoding='ascii')
        catalog = source / 'assets' / 'music_builtin' / 'catalog.json'
        if catalog.is_file() and not catalog.is_symlink():
            data = inside(source, 'assets/music_builtin/catalog.json').read_bytes().replace(b'\r\n', b'\n')
            if blob_hash(data) == CATALOG_BLOB:
                obj = json.loads(data)
                if isinstance(obj, list) and {row['file'] for row in obj} == set(BUILTIN_AUDIO):
                    tracks = {}
                    for row in obj:
                        src = inside(source, 'assets/music_builtin/' + row['file'])
                        if not src.is_file() or src.stat().st_size > 10 * 1024**2:
                            tracks.clear(); break
                        audio = src.read_bytes()
                        if hashlib.sha256(audio).hexdigest() != row['sha256']:
                            tracks.clear(); break
                        tracks[row['file']] = audio
                    if len(tracks) == len(BUILTIN_AUDIO):
                        folder = temporary / 'assets' / 'music_builtin'
                        folder.mkdir(parents=True, exist_ok=True)
                        (folder / 'catalog.json').write_bytes(data)
                        for filename, audio in tracks.items():
                            (folder / filename).write_bytes(audio)
        for rel in ('credentials', 'data/profiles', 'database', 'logs', 'output', 'assets'):
            (temporary / rel).mkdir(parents=True, exist_ok=True)
        # The workspace is not a Git repository. Prevent accidental staging if
        # its owner later initializes Git there. Never publish workspace state.
        (temporary / '.gitignore').write_text(
            'workspace.account.json\ncredentials/\ndata/\ndatabase/\nlogs/\noutput/\nassets/\nconfig*.yaml\n!config.example.yaml\n*.db*\n*.sqlite*\n.env*\n*.key\n*.pem\n__pycache__/\n.venv/\n',
            encoding='utf-8')
        p = temporary / ACCOUNT_FILE
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(record, f, indent=2); f.flush(); os.fsync(f.fileno())
        if target.exists() or target.is_symlink():
            raise ValueError('Workspace appeared during setup; refusing overwrite')
        temporary.rename(target)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return target


def inspect_workspace(path):
    path = no_links(path)
    record = account_record(path)
    if record is None:
        raise ValueError('Not a registered ClipForge workspace')
    for rel in ('clipforge.py', 'pipeline/master_dashboard.py', 'pipeline/workspace_auth.py', 'config.example.yaml'):
        if not inside(path, rel).is_file():
            raise ValueError('Workspace installation is incomplete: ' + rel)
    return path, record
