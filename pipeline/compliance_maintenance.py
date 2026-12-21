"""Local metadata maintenance with deliberately narrow, verifiable deletion scope.
No remote requests, video mutations, queue deletion or session reset.
"""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from pathlib import Path
from pipeline import channel_lifecycle as cl
from pipeline.api_data_retention import current, prune, inspect
from pipeline.privacy_controls import safe_file, count


def checked_db(root, name, c, configs):
    if c.get('publishing',{}).get('channel_id','default') != name:
        raise ValueError('Profile identity mismatch')
    p = safe_file(root,c.get('publishing',{}).get('database_path','database/publishing_queue.db'))
    for other, path in configs.items():
        if other == name: continue
        q = cl.local_path(root,cl.read_config(path).get('publishing',{}).get('database_path','database/publishing_queue.db'))
        if q == p or (p.exists() and q.exists() and p.samefile(q)):
            raise ValueError('Publishing database shared across profiles; no data removed')
    return p


def profile_config(root,name,c,configs):
    p=checked_db(root,name,c,configs)
    return dict(c,publishing=dict(c.get('publishing',{}),database_path=str(p)))


def expire_identity(root,name,now=None):
    # Caller must have stopped Master/connection writers, or be maintaining an
    # archived profile with no active dashboard. Never touch an external link.
    p=safe_file(root,Path(root)/'data'/'channel_identity'/(name+'.json'))
    if not p.is_file(): return 0
    try:
        r=json.loads(p.read_text(encoding='utf-8')); stamp=r.get('checked_at')
    except (ValueError,AttributeError,UnicodeError): stamp=None
    if current(stamp,now or datetime.now(timezone.utc)): return 0
    p.unlink(); return 1


def maintain_profile(root,name,c,configs,now=None):
    cfg=profile_config(root,name,c,configs)
    result = {'analytics_removed':prune(cfg,now)['removed'],
              'expired_identity_removed':expire_identity(root,name,now)}
    from pipeline.api_data_retention import expire_settled_public_uploads
    expiry=expire_settled_public_uploads(root,cfg,now)
    if expiry['applicable']:
        result.update(settled_metadata_expired=expiry['expired'], metadata_review_required=expiry['held'])
    return result


def erase_authorized_analytics(root,name,c,configs):
    cfg=profile_config(root,name,c,configs)
    return prune(cfg,all_snapshots=True)['removed']


def audit_profile(root,name,c,configs):
    cfg=profile_config(root,name,c,configs); p=Path(cfg['publishing']['database_path'])
    info=inspect(cfg)
    info.update(remote_id_rows=0, unresolved_uploads=0, recovery_rows=0, source_records=0)
    if p.is_file():
        with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
            db.execute('PRAGMA query_only=ON')
            exists=lambda t: db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',('table',t)).fetchone()
            if exists('publishing_queue'):
                info['remote_id_rows']=db.execute("SELECT COUNT(*) FROM publishing_queue WHERE channel_id=? AND COALESCE(youtube_video_id,'')<>''",(name,)).fetchone()[0]
                info['unresolved_uploads']=db.execute("SELECT COUNT(*) FROM publishing_queue WHERE channel_id=? AND status='uploading'",(name,)).fetchone()[0]
            if exists('upload_recovery'):
                info['recovery_rows']=db.execute('SELECT COUNT(*) FROM upload_recovery').fetchone()[0]
    source=cl.local_path(root,c.get('source_monitor',{}).get('database_path','database/source_registry.db'))
    info['source_records']=count(source,'discovered_videos')
    return info


def prune_orphan_analytics(root,name,c,configs):
    """Orphan snapshots have no provable authorization. Exclusive DB only.

    No queue or recovery rows are ever removed. Refuse mixed-owner databases.
    Caller holds offline/profile maintenance locks.
    """
    path=checked_db(root,name,c,configs)
    if not path.is_file(): return 0
    with closing(sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,timeout=5)) as db:
        db.execute('PRAGMA secure_delete=ON')
        db.execute('BEGIN IMMEDIATE')
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'analytics_snapshots' not in tables: return 0
        if 'publishing_queue' not in tables: raise ValueError('Cannot establish orphan ownership without queue schema')
        if db.execute('SELECT 1 FROM publishing_queue WHERE channel_id IS NULL OR channel_id<>? LIMIT 1',(name,)).fetchone():
            raise ValueError('Mixed-owner database; orphan cleanup refused')
        removed=db.execute('DELETE FROM analytics_snapshots WHERE NOT EXISTS (SELECT 1 FROM publishing_queue q WHERE q.id=analytics_snapshots.queue_id)').rowcount
        db.commit()
        return removed
