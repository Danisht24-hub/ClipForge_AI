"""Restore a profile's OAuth identity without opening a browser or trusting stale receipts."""
import copy
import hashlib
import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from pipeline.oauth_errors import describe


def token_binding(app, yt=None):
    yt=yt if yt is not None else app.config.get('youtube',{})
    try:
        path=app.root/Path(yt.get('token_path','credentials/token.json'))
        raw=path.read_bytes()
        obj=json.loads(raw)
        # Access-token refresh by a publishing worker normally preserves this identity.
        refresh=obj.get('refresh_token')
        identity=json.dumps([obj.get('client_id'),refresh],separators=(',',':')).encode() if refresh else raw
        return hashlib.sha256(identity).hexdigest()
    except (OSError,ValueError,TypeError,AttributeError): return None


def receipt_path(app):
    if not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}',app.channel): raise ValueError('Invalid profile')
    return app.root/'data'/'channel_identity'/(app.channel+'.json')


def saved_identity(app,binding,cid):
    if not binding or not cid: return {}
    try:
        r=json.loads(receipt_path(app).read_text(encoding='utf-8'))
        if r.get('binding')==binding and r.get('channel_id')==cid:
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
    cid=app.config.get('youtube',{}).get('expected_channel_id')
    actual=getattr(app,'verified_channel',None)
    if not cid or actual!=cid: return None
    # Existing tests/in-process callers may supply a verified identity directly.
    # All real dashboard verification paths record a binding before granting it.
    if hasattr(app,'_oauth_binding') and (not app._oauth_binding or app._oauth_binding!=token_binding(app)):
        return None
    return actual


def connection_status(app):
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


def check_remote(app,yt,interactive):
    from pipeline.youtube_auth import YouTubeAuth
    # A background check never writes/refreshes the token file on disk: the
    # uploader may be using it. Explicit interactive consent retains normal save.
    class ReadOnlyAuth(YouTubeAuth):
        def save_credentials(self,credentials): pass
    cls=YouTubeAuth if interactive else ReadOnlyAuth
    auth=cls(app.root/Path(yt.get('client_secrets','credentials/client_secrets.json')),app.root/Path(yt.get('token_path','credentials/token.json')))
    api=auth.authenticate(interactive=interactive)
    try: return auth.get_channel_info(api)
    finally:
        if hasattr(api,'close'): api.close()


def start_verification(app,interactive=False):
    with app.control_lock:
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
        before=token_binding(app,yt)
        app.verified_channel=None; app._oauth_binding=None
        if not interactive and before is None:
            app.oauth_state='not_connected'; app.oauth_message='No saved usable token. Connect / verify YouTube account.'
            return app.oauth_message
        app.oauth_running=True; app.oauth_state='checking'
        app.oauth_message='Checking saved connection…' if not interactive else 'Checking local token or opening Google consent window…'
    def worker():
        info=None; failure=None
        try:
            info=check_remote(app,yt,interactive)
            if info.get('channel_id')!=cid: failure=('mismatch','Connected account does not match this profile. Connect the correct YouTube channel.')
        except Exception as exc:
            failure=describe(exc)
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
                app.oauth_running=False
    threading.Thread(target=worker,daemon=True,name='oauth-check-'+app.channel).start()
    return 'Connection check started. No browser will open.' if not interactive else 'Google authorization requested. Refresh this page for verification status.'
