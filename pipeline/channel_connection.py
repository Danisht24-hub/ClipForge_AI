"""Restore a profile's OAuth identity without opening a browser or trusting stale receipts."""
import copy
import hashlib
import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from pipeline.oauth_errors import describe, confirmed_grant_loss
from pipeline.token_store import read_token, TokenStorageError


def token_binding(app, yt=None):
    yt=yt if yt is not None else app.config.get('youtube',{})
    try:
        path=app.root/Path(yt.get('token_path','credentials/token.json'))
        obj=read_token(path)
        # Access-token refresh by a publishing worker normally preserves this identity.
        refresh=obj.get('refresh_token')
        identity=json.dumps([obj.get('client_id'),refresh],separators=(',',':')).encode() if refresh else json.dumps(obj,sort_keys=True,separators=(',',':')).encode()
        return hashlib.sha256(identity).hexdigest()
    except (OSError,ValueError,TypeError,AttributeError,TokenStorageError): return None


def receipt_path(app):
    if not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}',app.channel): raise ValueError('Invalid profile')
    return app.root/'data'/'channel_identity'/(app.channel+'.json')


def saved_identity(app,binding,cid):
    if not binding or not cid: return {}
    try:
        r=json.loads(receipt_path(app).read_text(encoding='utf-8'))
        from pipeline.api_data_retention import current
        if r.get('binding')==binding and r.get('channel_id')==cid and current(r.get('checked_at'),datetime.now(timezone.utc)):
            return {'title':str(r['title'])[:200],'checked_at':str(r['checked_at'])[:40]}
    except (OSError,ValueError,KeyError,TypeError,AttributeError): pass
    return {}


def save_identity(app,binding,cid,title,checked_at):
    p=receipt_path(app); p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_name(p.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        tmp.write_text(json.dumps(dict(binding=binding,channel_id=cid,title=title,checked_at=checked_at)),encoding='utf-8')
        tmp.replace(p)
    finally: tmp.unlink(missing_ok=True)


def verified_destination(app):
    from pipeline.privacy_consent import allowed
    if not allowed(app.config): return None
    cid=app.config.get('youtube',{}).get('expected_channel_id')
    actual=getattr(app,'verified_channel',None)
    if not cid or actual!=cid: return None
    from pipeline.api_data_retention import current
    if hasattr(app,'oauth_checked_at') and not current(app.oauth_checked_at,datetime.now(timezone.utc)): return None
    # Existing tests/in-process callers may supply a verified identity directly.
    # All real dashboard verification paths record a binding before granting it.
    if hasattr(app,'_oauth_binding') and (not app._oauth_binding or app._oauth_binding!=token_binding(app)):
        return None
    return actual


def connection_status(app):
    from pipeline.privacy_consent import allowed, REQUIRED_MESSAGE
    if not allowed(app.config):
        return dict(state='consent_required', verified=False, title=app.channel, channel_id=app.config.get('youtube',{}).get('expected_channel_id'), checked_at=None, last_known=False, message=REQUIRED_MESSAGE)
    cid=app.config.get('youtube',{}).get('expected_channel_id')
    binding=token_binding(app)
    cached=saved_identity(app,binding,cid)
    configured=app.config.get('automation_policy',{}).get('channel_name') or app.channel
    verified=verified_destination(app)==cid and bool(cid)
    if getattr(app,'oauth_running',False): state='checking'
    elif verified: state='verified'
    elif getattr(app,'oauth_state',None)=='verified': state='changed'
    else: state=getattr(app,'oauth_state','not_connected')
    title=getattr(app,'oauth_title',None) if verified else cached.get('title')
    title=title or configured
    checked=getattr(app,'oauth_checked_at',None) if verified else cached.get('checked_at')
    default_message={'checking':'Checking saved YouTube connection…','changed':'Saved token changed; check the connection again.','not_connected':'No verified connection. Connect / verify YouTube account.'}
    message=default_message.get(state,getattr(app,'oauth_message','Connection not verified.'))
    return dict(state=state,verified=verified,title=title,channel_id=cid,checked_at=checked,last_known=bool(cached and not verified),message=message)



def desktop_client_data(path):
    """Read only the Google desktop client configuration, never a saved grant."""
    from pipeline.token_store import check_path
    try:
        path=check_path(path)
        if path.stat().st_size > 65536: raise ValueError('oversized')
        obj=json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(obj,dict) or set(obj)!={'installed'}: raise ValueError('not a desktop client')
        d=obj['installed']
        if not isinstance(d,dict): raise ValueError('invalid client')
        allowed={'client_id','project_id','auth_uri','token_uri','auth_provider_x509_cert_url','client_secret','redirect_uris'}
        if set(d)-allowed: raise ValueError('unexpected fields')
        if not isinstance(d.get('client_id'),str) or not re.fullmatch(r'[A-Za-z0-9._-]+\.apps\.googleusercontent\.com',d['client_id']): raise ValueError('invalid client id')
        if not isinstance(d.get('client_secret'),str) or not d['client_secret'].strip(): raise ValueError('missing client secret')
        if d.get('auth_uri') not in ('https://accounts.google.com/o/oauth2/auth','https://accounts.google.com/o/oauth2/v2/auth'): raise ValueError('invalid auth endpoint')
        if d.get('token_uri') not in ('https://oauth2.googleapis.com/token','https://accounts.google.com/o/oauth2/token'): raise ValueError('invalid token endpoint')
        return (json.dumps({'installed':d},indent=2)+'\n').encode('utf-8')
    except (OSError,ValueError,TypeError,KeyError,TokenStorageError):
        raise ValueError('OAuth client JSON is invalid or unsafe. Use the Google Cloud Desktop app client JSON, not a token or Web application client.') from None


def prepare_desktop_client(app,yt):
    """On explicit connect, provision a missing client from THIS installation only.

    Each profile owns its own client file and token. Never copy an authorization,
    search other workspaces, or replace an existing client configuration.
    """
    from pipeline.workspace_auth import inside, no_links
    from pipeline.token_store import check_path
    from pipeline.oauth_errors import AuthFailure
    root=no_links(app.root)
    dest=inside(root,yt.get('client_secrets','credentials/client_secrets.json'))
    token=inside(root,yt.get('token_path','credentials/token.json'))
    if dest==token or dest==token.with_name('playlist_token.json'):
        raise ValueError('OAuth client and token must use separate files.')
    if dest.exists():
        desktop_client_data(dest)
        return False
    # All newly created profiles have this private, fixed destination. Never
    # populate arbitrary configured paths or another profile's directory.
    if app.channel=='default':
        if token.is_file(): return False  # a valid saved grant may refresh without the desktop JSON
        raise AuthFailure('client_setup_required')
    if not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}',app.channel) or dest!=root/'credentials'/'profiles'/app.channel/'client_secrets.json':
        raise ValueError('Missing client at a custom path. Supply your desktop client at that path locally.')
    if token!=root/'credentials'/'profiles'/app.channel/'token.json':
        raise ValueError('New profile authorization must use its own token file.')
    source=inside(root,'credentials/client_secrets.json')
    # If the default profile explicitly chose a different local client, honor
    # that configuration only within the installation credential directory.
    default_config=root/'config.yaml'
    if not source.is_file() and default_config.is_file():
        from pipeline.channel_lifecycle import read_config
        default_yt=read_config(inside(root,default_config)).get('youtube',{})
        candidate=inside(root,default_yt.get('client_secrets','credentials/client_secrets.json'))
        if candidate.is_relative_to(root/'credentials') and not candidate.is_relative_to(root/'credentials/profiles') and candidate.is_file():
            source=candidate
    # Never infer from another profile, a token, Downloads or an external directory.
    if not source.is_file():
        if token.is_file(): return False
        raise AuthFailure('client_setup_required')
    data=desktop_client_data(source)
    dest.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    check_path(dest)
    fd=None;created=False
    try:
        fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600);created=True
        with os.fdopen(fd,'wb') as out:
            fd=None;out.write(data);out.flush();os.fsync(out.fileno())
    except FileExistsError:
        desktop_client_data(dest)  # another explicit request may have created it
        return False
    except BaseException:
        if fd is not None: os.close(fd)
        if created: dest.unlink(missing_ok=True)
        raise
    return True

def restricted_grant_check(app):
    from pipeline.release_guard import restricted
    return app.config.get('source_acquisition')=='local_only' and restricted(app.root)


def record_grant_loss(app, yt, binding):
    """Called with app.control_lock held, only after structured invalid_grant.
    Withdraw operational consent before touching caches. Do not delete media,
    unknown upload/session data, credentials or remote schedules.
    """
    from pipeline import channel_lifecycle as cl
    from pipeline.privacy_controls import disconnect_paths, safe_file
    from pipeline.privacy_consent import withdraw
    from pipeline.privacy_revocation import save_config
    from pipeline.automation_ui import refresh
    from pipeline.token_store import acquire_token_lock
    from pipeline.compliance_maintenance import checked_db, erase_authorized_analytics
    from pipeline.youtube_schedule_status import clear_scan_cache
    if not restricted_grant_check(app) or not binding:
        return False
    configs=cl.configurations(app.root)
    path=configs.get(app.channel)
    if path is None or path != app.config_path or path.read_bytes()!=app.original:
        raise ValueError('Profile changed; no automatic cleanup')
    c=cl.read_config(path)
    token=safe_file(app.root,yt.get('token_path','credentials/token.json'))
    with acquire_token_lock(token):
        if token_binding(app,yt)!=binding or c!=app.config:
            raise ValueError('Authorization changed; no automatic cleanup')
        # The saved gate survives a crash and blocks worker/API reconnects.
        withdraw(c)
        c.setdefault('publishing',{})['auto_upload']=False
        c['oauth_grant_review_required']=True
        save_config(path,c)
        refresh(app,c)
        app.verified_channel=None;app._oauth_binding=None
        app.oauth_title=None;app.oauth_checked_at=None
        clear_scan_cache(yt.get('expected_channel_id'))
        _,_,receipt=disconnect_paths(app.root,app,configs)
        receipt.unlink(missing_ok=True)
        checked_db(app.root,app.channel,c,configs)
        erase_authorized_analytics(app.root,app.channel,c,configs)
    return True


def check_remote(app,yt,interactive):
    from pipeline.youtube_auth import YouTubeAuth
    # Stage new/renewed credentials in memory until the expected channel is
    # verified. A wrong Google account never replaces a profile's saved grant.
    class DeferredAuth(YouTubeAuth):
        pending=None
        def save_credentials(self,credentials): self.pending=credentials
    periodic = not interactive and restricted_grant_check(app)
    # A background check refreshes an existing grant, not a new sign-in;
    # save any rotated token using the normal synchronized persistence path.
    auth_type = YouTubeAuth if periodic else DeferredAuth
    auth=auth_type(app.root/Path(yt.get('client_secrets','credentials/client_secrets.json')),app.root/Path(yt.get('token_path','credentials/token.json')))
    before_binding=token_binding(app,yt) if interactive else None
    if interactive:
        try: prepare_desktop_client(app,yt)
        except (ValueError,TokenStorageError):
            from pipeline.oauth_errors import AuthFailure
            raise AuthFailure('client_setup_invalid') from None
    kwargs={'interactive':interactive,'force_consent':bool(interactive and yt.get('_force_consent'))}
    if periodic:
        from pipeline.privacy_consent import allowed
        original = app.original
        kwargs.update(force_refresh=True,nonblocking_lock=True,require_existing_on_refresh=True,
                      before_save=lambda: allowed(app.config) and app.original==original and
                      app.config_path.read_bytes()==original and app.config.get('youtube',{})==yt)
    api=auth.authenticate(**kwargs)
    try:
        info=auth.get_channel_info(api)
        if interactive and info.get('channel_id')==yt.get('expected_channel_id') and auth.pending is not None:
            # Do not save after settings or acknowledgement changed during the browser flow.
            from pipeline.privacy_consent import require
            from pipeline.token_store import acquire_token_lock, inprocess_token_mutex
            with app.control_lock, inprocess_token_mutex(auth.token_path), acquire_token_lock(auth.token_path):
                require(app.config)
                current=app.config.get('youtube',{})
                if any(current.get(k)!=yt.get(k) for k in ('expected_channel_id','token_path','client_secrets')) or app.original!=app.config_path.read_bytes() or token_binding(app,yt)!=before_binding:
                    raise ValueError('Profile settings or token changed during consent; retry.')
                YouTubeAuth.save_credentials(auth,auth.pending)
        return info
    finally:
        if hasattr(api,'close'): api.close()


def start_verification(app,interactive=False):
    from pipeline.privacy_consent import allowed, REQUIRED_MESSAGE
    with app.control_lock:
        if not allowed(app.config):
            app.verified_channel=None;app._oauth_binding=None;app.oauth_state='consent_required';app.oauth_message=REQUIRED_MESSAGE
            if interactive: raise ValueError(REQUIRED_MESSAGE)
            return REQUIRED_MESSAGE
        if getattr(app,'oauth_running',False):
            if interactive: raise ValueError('Authorization already running')
            return 'Connection check already running.'
        if interactive:
            app._cleanup_exited()
            if app.child or app.original!=app.config_path.read_bytes(): raise ValueError('Stop automation before connecting')
        yt=copy.deepcopy(app.config.get('youtube',{})); cid=yt.get('expected_channel_id')
        if not cid or not re.fullmatch(r'UC[A-Za-z0-9_-]{22}',cid):
            if interactive: raise ValueError('Save the channel ID in review mode first')
            return 'No destination channel configured.'
        if interactive and getattr(app,'oauth_state',None)=='mismatch': yt['_force_consent']=True
        before=token_binding(app,yt)
        app.verified_channel=None; app._oauth_binding=None
        if not interactive and before is None:
            app.oauth_state='not_connected'; app.oauth_message='No saved usable token. Connect / verify YouTube account.'
            return app.oauth_message
        app.oauth_running=True; app.oauth_interactive=interactive; app.oauth_state='checking'
        app.oauth_message='Checking saved connection…' if not interactive else 'Checking local token or opening Google consent window…'
    def worker():
        info=None; failure=None; grant_lost=False
        try:
            if interactive:
                from contextlib import ExitStack
                from pipeline.application_lock import ApplicationLock
                from pipeline.workspace_auth import inside
                from pipeline.oauth_errors import AuthFailure
                # Hold only this profile's process/publisher locks while the browser
                # is open. Other profiles may continue their own work.
                paths={inside(app.root,app.config.get('orchestrator',{}).get('instance_lock','database/orchestrator.lock')),
                       inside(app.root,app.config.get('publishing',{}).get('worker_lock','database/publishing_worker.lock'))}
                with ExitStack() as stack:
                    for path in sorted(paths,key=str):
                        lock=ApplicationLock(path)
                        if not lock.acquire(): raise AuthFailure('worker_active')
                        stack.callback(lock.release)
                    info=check_remote(app,yt,interactive)
            else:
                info=check_remote(app,yt,interactive)
            if info.get('channel_id')!=cid: failure=('mismatch','Connected account does not match this profile. Connect the correct YouTube channel.')
        except Exception as exc:
            failure=describe(exc)
            grant_lost=confirmed_grant_loss(exc)
        finally:
            with app.control_lock:
                after=token_binding(app,yt)
                current=app.config.get('youtube',{})
                if current.get('expected_channel_id')!=cid or current.get('token_path','credentials/token.json')!=yt.get('token_path','credentials/token.json') or (not interactive and before!=after) or (not after and not failure):
                    failure=('changed','Channel settings or saved token changed. Check the connection again.')
                if not failure and info:
                    app._oauth_binding=after; app.verified_channel=cid
                    app.oauth_title=str(info.get('title') or cid)[:200]
                    app.oauth_checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds')
                    app.oauth_state='verified'; app.oauth_message='Verified: '+app.oauth_title
                    try: save_identity(app,after,cid,app.oauth_title,app.oauth_checked_at)
                    except OSError: pass  # Live verification remains valid even if caching fails.
                else:
                    app.oauth_state,app.oauth_message=failure or ('unverified','Connection not verified.')
                    if app.oauth_state in ('reconnect_required','mismatch','no_channel'):
                        # Do not display a formerly verified title after a definitive failure.
                        try:
                            from pipeline.privacy_controls import safe_file
                            safe_file(app.root,receipt_path(app)).unlink(missing_ok=True)
                        except (ValueError,OSError): pass
                    if app.oauth_state=='reconnect_required' and before and after==before and restricted_grant_check(app):
                        if grant_lost and not interactive:
                            try:
                                if record_grant_loss(app,yt,before):
                                    app.oauth_message='Saved Google grant rejected. Publishing paused; cached analytics removed. Stop the profile and use local disconnect before reconnecting.'
                            except Exception:
                                app.oauth_message='Google grant rejected. Automatic cache cleanup could not be confirmed; stop the profile and use local disconnect.'
                    elif app.oauth_state=='reconnect_required' and before and after==before:
                        # Do not clear another grant's data if token/profile changed.
                        # Delete only assigned statistics; queue and uncertain upload guards remain.
                        try:
                            from pipeline import channel_lifecycle as cl
                            from pipeline.compliance_maintenance import erase_authorized_analytics
                            configs=cl.configurations(app.root)
                            if app.channel not in configs or cl.read_config(configs[app.channel])!=app.config:
                                raise ValueError("Profile changed during verification")
                            erase_authorized_analytics(app.root,app.channel,app.config,configs)
                        except Exception:
                            # A failed local cache purge must be visible; never leak remote errors.
                            app.oauth_message+=' Cached analytics removal could not be confirmed; stop workers and run the compliance audit.'
                app.oauth_running=False; app.oauth_interactive=False
    threading.Thread(target=worker,daemon=True,name='oauth-check-'+app.channel).start()
    return 'Connection check started. No browser will open.' if not interactive else 'Google authorization requested. Refresh this page for verification status.'
