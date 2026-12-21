"""Local privacy controls. Not a public consent or compliance certification."""
import html
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from pipeline import channel_lifecycle as cl
from pipeline.channel_connection import receipt_path

from pipeline.privacy_consent import NOTICE_VERSION, accepted, allowed, acknowledge
NOTICE = ('Local development preview: ClipForge stores source recordings, transcripts, clips, configuration, '
          'Google OAuth credentials, YouTube metadata, schedules, job history and optional analytics on this device. '
          'Google handles sign-in. Authorized uploads send media and metadata to YouTube. Windows OAuth tokens are protected using the current Windows account after migration or save. New token writes on other operating systems use owner-only plaintext development files. Client configuration and old backups are separate. Media cleanup is not full API-data erasure. Do not share credentials or backups. '
          'No precise location is required. New profiles need a current acknowledgement before operational activity. Withdrawing it blocks new operational work and pauses uploads; existing records and Google authorization remain until separately removed. Google schedules already confirmed are unaffected. Only process content you have rights and applicable platform permission to use. This notice is not the final public privacy policy.')


def notice_status(c):
    if c.get('oauth_grant_review_required') is True:
        return 'Saved Google grant rejected. Uploads paused. Stop this profile and use Disconnect locally to finish cache and credential removal before acknowledging again.'
    p=c.get('privacy_notice',{})
    if accepted(c):
        return 'Local notice acknowledged · '+p['acknowledged_at'][:40]
    if not allowed(c): return 'Privacy acknowledgement required before operation.'
    return 'Local notice not yet acknowledged (existing development automation unaffected).'


def count(path,table):
    if not path.is_file(): return 0
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
        if not db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',('table',table)).fetchone(): return 0
        return db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]


def inventory(root,c):
    # Only fixed table names and counts; never return titles, paths, IDs, tokens or session URIs.
    dbs=[('source_monitor','database/source_registry.db',('discovered_videos','monitored_sources')),
         ('processing','database/processing_queue.db',('processing_jobs','publishing_handoffs')),
         ('publishing','database/publishing_queue.db',('publishing_queue','upload_recovery','clip_fingerprints','analytics_snapshots','media_cleanup'))]
    parts=[]
    for section,default,tables in dbs:
        p=cl.local_path(root,c.get(section,{}).get('database_path',default))
        for t in tables: parts.append(f'{t}: {count(p,t)}')
    return 'Local record inventory (counts only; not a full export): '+ ' · '.join(parts)+'. Media, logs, backups and credential files are separate.'


def safe_file(root,p):
    root=Path(root).resolve(); p=Path(p)
    if not p.is_absolute(): p=root/p
    if not p.is_relative_to(root) or p.resolve()!=p:
        raise ValueError('Unsafe or external credential/receipt path; no files removed')
    cursor=root
    for part in p.relative_to(root).parts:
        cursor=cursor/part
        if cursor.exists() or cursor.is_symlink():
            if cl.linked(cursor): raise ValueError('Linked credential/receipt path; no files removed')
    if p.exists() and (not p.is_file() or p.stat().st_nlink!=1):
        raise ValueError('Shared or non-regular credential/receipt file; no files removed')
    return p


def disconnect_paths(root,app,configs):
    root=Path(root).resolve(); name=app.channel
    yt=app.config.get('youtube',{})
    token=safe_file(root,yt.get('token_path','credentials/token.json'))
    expected=root/'credentials'/'token.json' if name=='default' else root/'credentials'/'profiles'/name/'token.json'
    if token!=expected: raise ValueError('Custom token path; automatic local removal is not supported')
    playlist=safe_file(root,token.with_name('playlist_token.json'))
    receipt=safe_file(root,receipt_path(app))
    for other,path in configs.items():
        c=cl.read_config(path)
        for value in cl.path_strings(c):
            # The current profile's token is the sole permitted reference.
            if other==name and value==yt.get('token_path','credentials/token.json'): continue
            q=cl.local_path(root,value)
            if q in (token,playlist,receipt): raise ValueError('Credential or identity receipt referenced by another setting/profile')
        if cl.local_path(root,c.get('youtube',{}).get('client_secrets','credentials/client_secrets.json')) in (token,playlist,receipt):
            raise ValueError('Token path overlaps OAuth client configuration')
    return token,playlist,receipt


def panel(name,token,c):
    e=lambda x:html.escape(str(x),quote=True)
    def form(action,label,fields=''):
        return f'<form method="post"><input type="hidden" name="token" value="{e(token)}"><input type="hidden" name="action" value="{action}"><input type="hidden" name="profile" value="{e(name)}">{fields}<button>{label}</button></form>'
    return ('<details class="cf-privacy"><summary>Privacy &amp; data controls</summary><p>'+e(NOTICE)+'</p>'
            '<p class="cf-privacy-status">'+e(notice_status(c))+'</p><p>Stop this profile before recording acknowledgement or disconnecting. Other local records are retained. '
            'For full local profile removal, use Channel lifecycle (where supported). '
            'To revoke Google access remotely, use <a href="https://myaccount.google.com/connections" target="_blank" rel="noopener noreferrer">Google Account connections</a>; '
            'revocation can affect other accounts/profiles using the same grant. Local disconnect does not revoke Google access or cancel schedules. For explicit remote revocation and isolated profile erasure, close Master Control and use tools/privacy_revocation.py (see upgrade instructions).</p>'
            +form('privacy_ack','Acknowledge local notice','<label><input type="checkbox" name="confirm" value="yes" required> I read this local development notice.</label>')
            +form('privacy_withdraw','Withdraw acknowledgement / require consent','<label><input type="checkbox" name="confirm" value="yes" required> Pause uploads and block new operational work until I acknowledge the current notice. Existing data and remote schedules remain.</label>')
            +form('privacy_inventory','View local record inventory')
            +form('privacy_disconnect','Disconnect locally','<label>Type profile name ('+e(name)+')<input name="disconnect_name" required autocomplete="off"></label><label><input type="checkbox" name="confirm" value="yes" required> Pause uploads and remove this profile’s saved upload/playlist tokens and identity receipt. Remove cached analytics as well; keep processing and publishing history and remote schedules.</label>')+'</details>')
