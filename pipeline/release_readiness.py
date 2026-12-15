"""Conservative offline release assessment. Never outputs identifiers, paths or secrets.

This is a developer gate, not proof of compliance, and never authorizes publishing.
"""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from pipeline import channel_lifecycle as cl
from pipeline.compliance_maintenance import audit_profile
from pipeline.local_source_policy import local_only
from pipeline.privacy_consent import accepted
from pipeline.privacy_controls import safe_file
from pipeline.token_store import encrypted, read_token
from pipeline.api_data_retention import current

BASE_SCOPES = frozenset(('https://www.googleapis.com/auth/youtube.upload', 'https://www.googleapis.com/auth/youtube.readonly'))


def metadata_inventory(root, name, cfg, configs):
    """Count potential API-data records, without guessing provenance or refreshing timestamps."""
    counts = audit_profile(root,name,cfg,configs)
    counts.update(remote_source_rows=0,remote_recovery_rows=0,session_rows=0,playlist_rows=0,stale_remote_queue_rows=0,foreign_queue_rows=0)
    path=safe_file(root,cfg.get('publishing',{}).get('database_path','database/publishing_queue.db'))
    if not path.is_file(): return counts
    now=datetime.now(timezone.utc)
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.execute('PRAGMA query_only=ON')
        def cols(t): return {r[1] for r in db.execute('PRAGMA table_info('+t+')')}
        def count(sql,args=()): return db.execute(sql,args).fetchone()[0]
        q=cols('publishing_queue')
        if q:
            counts['foreign_queue_rows']=count('SELECT COUNT(*) FROM publishing_queue WHERE channel_id IS NULL OR channel_id<>?',(name,))
            if 'source_url' in q: counts['remote_source_rows']=count("SELECT COUNT(*) FROM publishing_queue WHERE channel_id=? AND COALESCE(source_url,'')<>''",(name,))
            if {'youtube_video_id','updated_at'}<=q:
                # updated_at is not proof of remote refresh, only a lower bound on stale rows.
                stamps=db.execute("SELECT updated_at FROM publishing_queue WHERE channel_id=? AND COALESCE(youtube_video_id,'')<>''",(name,))
                counts['stale_remote_queue_rows']=sum(not current(row[0],now) for row in stamps)
        r=cols('upload_recovery')
        if 'youtube_video_id' in r: counts['remote_recovery_rows']=count("SELECT COUNT(*) FROM upload_recovery WHERE COALESCE(youtube_video_id,'')<>''")
        if 'session_uri' in r: counts['session_rows']=count("SELECT COUNT(*) FROM upload_recovery WHERE COALESCE(session_uri,'')<>''")
        if cols('playlist_assignments'): counts['playlist_rows']=count('SELECT COUNT(*) FROM playlist_assignments')
    return counts


def token_check(root,cfg):
    """Only boolean outcomes. A protected envelope alone does not prove readability."""
    path=safe_file(root,cfg.get('youtube',{}).get('token_path','credentials/token.json'))
    if not path.is_file(): return 'missing'
    if not encrypted(path): return 'not_encrypted'
    obj=read_token(path)
    scopes=obj.get('scopes', [])
    if isinstance(scopes,str): scopes=scopes.split()
    if not isinstance(scopes,list) or not all(isinstance(s,str) for s in scopes): return 'scopes_unconfirmed'
    if set(scopes)!=BASE_SCOPES: return 'scopes_unconfirmed'
    if not obj.get('refresh_token'): return 'refresh_missing'
    return 'protected_expected_scopes'


def assess(root,name,cfg,configs):
    issues=[]
    if cfg.get('source_acquisition')!='local_only' or not local_only(cfg): issues.append('Legacy or unrecognized source acquisition; not a public candidate.')
    if not accepted(cfg): issues.append('Current privacy notice not acknowledged.')
    if cfg.get('source_monitor',{}).get('enabled') is True: issues.append('Remote source monitoring enabled in configuration.')
    if cfg.get('editing_v12',{}).get('playlist_enabled') is True: issues.append('Optional playlist configuration requests a broader scope; disable before submission.')
    try:
        state=token_check(root,cfg)
    except (OSError,ValueError,RuntimeError,TypeError): state='unreadable'
    if state!='protected_expected_scopes': issues.append('Upload token status: '+state+'.')
    try:
        path=safe_file(root,cfg.get('youtube',{}).get('token_path','credentials/token.json'))
        if safe_file(root,path.with_name('playlist_token.json')).exists(): issues.append('Saved optional playlist authorization requires review/revocation.')
    except (OSError,ValueError,RuntimeError): issues.append('Playlist token path cannot be safely assessed.')
    try:
        counts=metadata_inventory(root,name,cfg,configs)
        if counts['expired_or_invalid'] or counts['unassigned']: issues.append('Expired or unassigned analytics require maintenance.')
        if counts['remote_source_rows'] or counts['source_records']: issues.append('Historical source records require provenance and retention review.')
        if counts['remote_id_rows'] or counts['remote_recovery_rows'] or counts['session_rows'] or counts['playlist_rows']:
            issues.append('Persistent API identifiers/recovery records require verified refresh or erasure; no automatic queue deletion.')
        if counts['foreign_queue_rows']: issues.append('Mixed-owner queue; isolation requires review.')
        if counts['unresolved_uploads']: issues.append('Unresolved uploads: reconcile before any retry; reservations retained.')
    except (OSError,ValueError,RuntimeError,sqlite3.Error,TypeError,KeyError):
        counts={};issues.append('Database inventory unavailable or unsafe; inspect while stopped.')
    return {'profile':name,'token_status':state,'counts':counts,'local_findings':issues}


def report(root):
    configs=cl.configurations(root)
    profiles=[assess(root,n,cl.read_config(p),configs) for n,p in configs.items()]
    return {'production_ready':False,'profiles':profiles,'manual_gates':[
        'Complete API metadata retention and revocation erasure across queues, logs, backups and offline profiles.',
        'Managed workspace erasure is available offline; verify native Windows erasure, external backups, default-profile handling and OS-level user isolation. The restricted private candidate disables legacy acquisition through application guards, but is not a security sandbox.',
        'Review YouTube upload required minimum functionality, user control and branding; verify public support contact and policy against actual build.',
        'Verify native Windows token handling and live Google scopes, consent, upload, and deletion on a disposable account.',
        'Record exact candidate demo, confirm production project and domain with Google, submit only once all requirements are implemented.',
    ]}
