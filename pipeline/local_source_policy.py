"""Local acquisition policy for newly enrolled profiles. Not a DRM or legal verifier."""
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

MESSAGE = 'Local-file mode: import your own original or lawfully supplied video in Creator Studio. Remote downloads and YouTube source monitoring are disabled.'

def local_only(config):
    from pipeline.release_guard import restricted
    return restricted() or config.get('source_acquisition', 'legacy_development') != 'legacy_development'

def require_remote(config):
    if local_only(config):
        raise ValueError(MESSAGE)

def enable_private_sources(root, config, confirmed):
    """Explicitly opt into the original authorized-source workflow on a source install.

    Keep public/managed distribution guard, consent, and existing records intact.
    This never grants copyright or platform permission and never starts workers.
    """
    from pipeline.release_guard import restricted
    from pipeline.privacy_consent import require, accepted
    if restricted() or restricted(root):
        raise ValueError('This restricted distribution or managed workspace supports local files only.')
    require(config)
    if not accepted(config):
        raise ValueError('Acknowledge the current privacy notice before enabling private YouTube sources.')
    if confirmed is not True:
        raise ValueError('Confirm content rights and applicable platform permission first.')
    if config.get('source_acquisition') != 'local_only':
        raise ValueError('This action is for an enrolled local-file profile only.')
    config['source_acquisition']='legacy_development'
    config['privacy_consent_required']=True
    config.setdefault('source_monitor',{})['enabled']=False
    config.setdefault('processing',{}).update(enabled=False,auto_enqueue=False,auto_process=False)
    config.setdefault('orchestrator',{})['enabled']=False
    config['orchestrator'].setdefault('services',{}).update(source_monitor=False,processing_scheduler=False,processing_worker=False,publishing_handoff=False)
    # Keep saved destination, publishing mode, rates, schedules, and source list.
    # The operator explicitly restarts the workflow and resumes uploads after setup.
    config.setdefault('editing_v12',{})['pause_uploads']=True


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()

def receipt(path):
    return {'version': 1, 'origin': 'user_supplied_local', 'sha256': digest(path),
            'confirmed_at': datetime.now(timezone.utc).isoformat()}

def valid(record):
    if not isinstance(record, dict) or record.get('version') != 1 or record.get('origin') != 'user_supplied_local':
        return False
    try:
        stamp = datetime.fromisoformat(record['confirmed_at'])
        return bool(re.fullmatch(r'[0-9a-f]{64}', record['sha256'])) and stamp.utcoffset() is not None and stamp <= datetime.now(timezone.utc)
    except (ValueError, TypeError, KeyError, OverflowError):
        return False

def verify_input(path, record):
    if not valid(record) or digest(path) != record['sha256']:
        raise ValueError('Local source acknowledgement or file hash is missing or changed; import again.')
