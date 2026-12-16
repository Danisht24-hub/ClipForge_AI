"""Explicit offline-profile privacy operations. No remote video mutations."""
import argparse
import os
import sqlite3
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode
from urllib.request import Request, HTTPRedirectHandler, build_opener
from urllib.error import HTTPError, URLError

import yaml
from pipeline import channel_lifecycle as cl
from pipeline import privacy_controls as pc
from pipeline.privacy_consent import withdraw
from pipeline.token_store import read_token, TokenStorageError
from pipeline.application_lock import ApplicationLock

ENDPOINT = 'https://oauth2.googleapis.com/revoke'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def revoke_token(token, opener=None):
    """Send token in TLS request body only; never log remote body or secrets."""
    request = Request(ENDPOINT, data=urlencode({'token': token}).encode('ascii'),
                      headers={'Content-Type': 'application/x-www-form-urlencoded'}, method='POST')
    try:
        with (opener or build_opener(NoRedirect())).open(request, timeout=15) as response:
            return response.status == 200
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return False


def save_config(path, config):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.privacy-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            yaml.safe_dump(config, f, sort_keys=False, allow_unicode=True)
            f.flush(); os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def stopped_profiles(root):
    """Require Master closed, all profile orchestrators and publishers idle."""
    with ExitStack() as stack:
        stack.enter_context(ApplicationLock(root/'data'/'master.lock'))
        configs = cl.configurations(root)
        locks = set().union(*(cl.lock_paths(root, cl.read_config(p)) for p in configs.values()))
        locks.discard(root/'data'/'master.lock')
        for lock in sorted(locks, key=str):
            stack.enter_context(ApplicationLock(lock))
        if configs != cl.configurations(root):
            raise ValueError('Profile list changed; retry with all applications closed.')
        yield configs


def paths(root, name, config, configs):
    return pc.disconnect_paths(root, SimpleNamespace(root=root, channel=name, config=config), configs)


def inspect(root, name, config, configs):
    files = paths(root, name, config, configs)
    return {'upload_token_present': files[0].is_file(), 'playlist_token_present': files[1].is_file(),
            'identity_receipt_present': files[2].is_file(),
            'uploads_paused': config.get('editing_v12', {}).get('pause_uploads') is True,
            'isolated_profile_erase_supported': name != 'default'}


def revoke(root, name, config_path, config, configs, send=revoke_token):
    if config_path.name == 'config.deleting.yaml':
        raise ValueError('Deletion already started; finish local erasure instead.')
    token_paths = paths(root, name, config, configs)
    from pipeline.compliance_maintenance import checked_db, erase_authorized_analytics
    checked_db(root,name,config,configs)
    tokens = []
    from pipeline.token_store import acquire_token_lock
    # Read and validate every existing credential under its token lock before making any remote request.
    with ExitStack() as tok_stack:
        for p in sorted(token_paths[:2], key=str):
            tok_stack.enter_context(acquire_token_lock(p))
        for p in token_paths[:2]:
            if not p.exists(): continue
            try:
                obj = read_token(p)
                token = obj.get('refresh_token') or obj.get('token')
                if not isinstance(token, str) or not token.strip(): raise ValueError()
            except (OSError, ValueError, TokenStorageError):
                raise ValueError('Saved authorization is unreadable; revoke via Google Account connections instead.') from None
            if token not in tokens: tokens.append(token)
    if not tokens:
        raise ValueError('No saved token to revoke. Confirm remote access in Google Account connections.')
    # Fail closed before network activity; withdrawal also blocks new operational work.
    withdraw(config)
    save_config(config_path, config)
    confirmed = 0
    for token in tokens:
        if send(token): confirmed += 1
    if confirmed != len(tokens):
        # A failed second token can mean the first revoked the entire grant. Do not guess.
        raise ValueError('Remote revocation not fully confirmed. Uploads paused and acknowledgement withdrawn. Saved tokens retained; check Google Account connections, then use local disconnect. No queue or media deleted.')
    try:
        erase_authorized_analytics(root,name,config,configs)
    except (OSError,ValueError,RuntimeError, sqlite3.Error):
        raise ValueError('Remote revocation confirmed; analytics removal incomplete. Uploads paused; saved tokens retained for local cleanup. Use offline maintenance and local disconnect.') from None
    try:
        from pipeline.youtube_schedule_status import clear_scan_cache
        with ExitStack() as tok_stack:
            for p in sorted(token_paths[:2], key=str):
                tok_stack.enter_context(acquire_token_lock(p))
            for p in token_paths:
                p.unlink(missing_ok=True)
        clear_scan_cache(config.get('youtube', {}).get('expected_channel_id'))
    except OSError:
        raise ValueError('Google confirmed revocation but local credential removal was incomplete. Uploads remain paused; retry local disconnect.') from None
    return confirmed


def erase(root, name, config_path, config, configs):
    """Explicitly destroy an isolated profile, not just selected API rows."""
    if name == 'default': raise ValueError('Default profile shares project paths; automatic full erasure not supported.')
    if config_path.name not in cl.CONFIG_NAMES[1:]: raise ValueError('Archive the profile before permanent erasure.')
    token, playlist, _ = paths(root, name, config, configs)
    if token.exists() or playlist.exists():
        raise ValueError('Saved tokens still present; revoke and disconnect before erasure.')
    trees = cl.owned_trees(root, name, config, configs)
    if config_path.name == cl.CONFIG_NAMES[1]: cl.check_idle(root, config, erase=True)
    cl.purge(root, name, config_path, config, trees)
    return trees, cl.lock_paths(root, config)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status','revoke','erase'])
    parser.add_argument('--project', type=Path, default=Path.cwd())
    parser.add_argument('--profile', required=True)
    parser.add_argument('--confirm-profile')
    parser.add_argument('--ack-shared-grant-risk', action='store_true')
    parser.add_argument('--confirm-remote-revoked', action='store_true')
    a = parser.parse_args(argv)
    root = a.project.resolve(); name = a.profile
    if not cl.NAME.fullmatch(name) or not (root/'clipforge.py').is_file():
        parser.error('Choose the configured ClipForge project and exact profile name.')
    if a.action != 'status' and a.confirm_profile != name:
        parser.error('Destructive action requires --confirm-profile with exact profile name.')
    if a.action == 'revoke' and not a.ack_shared_grant_risk:
        parser.error('Google can revoke other tokens for the same user/project. Explicit --ack-shared-grant-risk required.')
    if a.action == 'erase' and not a.confirm_remote_revoked:
        parser.error('First verify removal of remote access; then explicitly confirm with --confirm-remote-revoked.')
    removed = None
    try:
        with stopped_profiles(root) as configs:
            if name not in configs: raise ValueError('Unknown profile.')
            path = configs[name]; config = cl.read_config(path)
            if config.get('publishing', {}).get('channel_id','default') != name:
                raise ValueError('Profile identity mismatch.')
            if a.action == 'status':
                for k,v in inspect(root,name,config,configs).items(): print(f'{k}: {v}')
                print('Status only: no Google request or data deletion.')
            elif a.action == 'revoke':
                count = revoke(root,name,path,config,configs)
                print(f'Google confirmed {count} unique token revocation request(s). Local tokens, identity receipt and assigned analytics snapshots removed. Uploads paused and acknowledgement withdrawn. Other grants may be affected. Local history and remote videos/schedules retained.')
            else:
                removed = erase(root,name,path,config,configs)
                print('Isolated profile data removed. Remote videos and schedules unchanged. External logs, copies and backups require separate inspection.')
        if removed: cl.remove_empty_trees(*removed)
    except (ValueError, RuntimeError, OSError) as exc:
        # OSError can contain paths, but never expose raw token data or server bodies.
        print('Action refused or incomplete: '+(str(exc) if isinstance(exc,(ValueError,RuntimeError)) else type(exc).__name__))
        return 1
    return 0
