"""Read-only ClipForge audit. Run from the project directory with its venv.
No OAuth access, no uploads, no deletes, no database migrations, no raw log export.
"""
import argparse
import json
import sqlite3
import urllib.request
from pathlib import Path
from datetime import datetime, timezone, timedelta
from contextlib import closing
from collections import Counter


def read_db(path, fn):
    if not path.is_file(): return {'available': False}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=5)) as c:
            c.row_factory=sqlite3.Row
            c.execute('PRAGMA query_only=ON')
            tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            result=fn(c,tables)
            result['quick_check_ok']=all(r[0]=='ok' for r in c.execute('PRAGMA quick_check'))
            return result
    except sqlite3.Error as e: return {'database_error': type(e).__name__}


def counts(c, table, column, where='', args=()):
    return dict(c.execute(f'SELECT {column}, COUNT(*) FROM {table} {where} GROUP BY {column}',args).fetchall())


def classify(msg):
    s=str(msg or '').lower().replace('’', "'")
    if 'authentication required' in s or 'sign in to confirm' in s: return 'source_authentication_required'
    for name, terms in [('duplicate',('duplicate','fingerprint')),('storage',('storage','disk space','no space')),('authorization',('authorization','authorized','permission','ownership')),('oauth',('oauth','credential','token expired')),('rate_limit',('quota','rate limit','429','cooldown')),('visibility',('visibility','privacy','schedule','publishat')),('media',('ffmpeg','ffprobe','duration','decode','render','file not found')),('network',('network','connection','timeout','timed out')),('worker',('worker','heartbeat','interrupted','shutdown'))]:
        if any(t in s for t in terms): return name
    return 'other' if s else None


def utc(s):
    try: return datetime.fromisoformat(s.replace('Z','+00:00')).astimezone(timezone.utc)
    except (ValueError, AttributeError, TypeError): return None


def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--config',default='config.yaml'); parser.add_argument('--port',type=int,default=8772); a=parser.parse_args()
    import yaml
    root=Path.cwd(); config=yaml.safe_load(Path(a.config).read_text(encoding='utf-8-sig')); now=datetime.now(timezone.utc)
    pub=config.get('publishing',{}); proc=config.get('processing',{}); src=config.get('source_monitor',{}); orch=config.get('orchestrator',{}); policy=config.get('automation_policy',{}); life=config.get('lifecycle',{}); yt=config.get('youtube',{}); channel=pub.get('channel_id','default')
    out={'checked_at_utc':now.isoformat(),'version_config':config.get('pipeline',{}).get('version'),'mode':policy.get('mode'),'public_consent_matches':bool(yt.get('expected_channel_id') and policy.get('public_channel_consent')==yt.get('expected_channel_id')),'schedule_consent_matches':bool(yt.get('expected_channel_id') and life.get('schedule_channel')==yt.get('expected_channel_id')),'settings':{'processing':proc.get('auto_process'),'auto_upload':pub.get('auto_upload'),'source_monitor':src.get('enabled'),'duplicates':config.get('duplicates',{}).get('enabled'),'min_duration':policy.get('min_duration',30),'max_duration':policy.get('max_duration',60),'daily_upload_limit':pub.get('max_uploads_per_day',3),'upload_interval_hours':pub.get('upload_interval_hours',4),**{k:life.get(k) for k in ('schedule','cleanup','protect','publish_times','backlog_days','min_free_gb','max_media_gb')}}}
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f'http://127.0.0.1:{a.port}/api/status',timeout=5) as r: status=json.load(r)
        out['dashboard']={k:status.get(k) for k in ('recorded_orchestrator_state','recorded_at','services','dashboard_owned_process_running','source_counts','processing_counts','publishing_counts','disk_free_gb','switches')}
        stamp=utc(status.get('recorded_at')); out['dashboard']['recorded_state_age_seconds']=round((now-stamp).total_seconds()) if stamp else None
        out['dashboard']['recorded_state_stale']=not stamp or (now-stamp).total_seconds()>120
        out['dashboard']['port']=a.port
    except Exception as e: out['dashboard']={'reachable':False,'port':a.port,'error_type':type(e).__name__}
    try:
        sources=yaml.safe_load(Path(src.get('sources_file','sources.yaml')).read_text(encoding='utf-8-sig')).get('sources',[])
        out['source_config']={'total':len(sources),'enabled':sum(x.get('enabled') is True for x in sources),'enabled_authorized':sum(x.get('enabled') is True and x.get('reuse_authorized') is True for x in sources)}
    except Exception as e: out['source_config']={'error_type':type(e).__name__}
    def source_db(c,t):
        if 'discovered_videos' not in t: return {'schema_missing':True}
        return {'videos':counts(c,'discovered_videos','status'),'sources':[dict(r) for r in c.execute('SELECT initialized,last_checked_at FROM monitored_sources')]}
    def processing_db(c,t):
        if 'processing_jobs' not in t: return {'schema_missing':True}
        rows=c.execute("SELECT id,status,attempts,max_attempts,error_message,next_attempt_at,heartbeat_at FROM processing_jobs WHERE status IN ('running','retry_wait','failed','pending') ORDER BY id DESC LIMIT 50")
        return {'counts':counts(c,'processing_jobs','status'),'active_or_failed':[dict(id=r['id'],status=r['status'],attempts=r['attempts'],max_attempts=r['max_attempts'],reason_category=classify(r['error_message']),next_attempt_at=r['next_attempt_at'],heartbeat_at=r['heartbeat_at']) for r in rows]}
    def publishing_db(c,t):
        if 'publishing_queue' not in t: return {'schema_missing':True}
        result={'counts':counts(c,'publishing_queue','status','WHERE channel_id=?',(channel,))}
        rows=list(c.execute('SELECT id,status,duration,video_path,video_hash,youtube_video_id FROM publishing_queue WHERE channel_id=? ORDER BY id',(channel,)))
        fps={r[0] for r in c.execute('SELECT queue_id FROM clip_fingerprints')} if 'clip_fingerprints' in t else set()
        result['fingerprint_records']=sum(r['id'] in fps for r in rows)
        result['uploaded_missing_original_and_fingerprint']=[r['id'] for r in rows if r['status'] in ('uploaded','published') and not Path(r['video_path']).is_file() and r['id'] not in fps]
        result['approved_under_30s']=[r['id'] for r in rows if r['status']=='approved' and (r['duration'] or 0)<30]
        result['approved_missing_original']=[r['id'] for r in rows if r['status']=='approved' and not Path(r['video_path']).is_file()]
        if 'upload_recovery' in t:
            columns={r[1] for r in c.execute('PRAGMA table_info(upload_recovery)')}
            fields='r.queue_id,r.state,r.attempts,r.last_error,r.next_retry_at,r.completed_at'+(' ,r.publish_at,r.schedule_confirmed,r.privacy_status' if {'publish_at','schedule_confirmed','privacy_status'}<=columns else '')
            rr=[dict(r) for r in c.execute(f'SELECT {fields} FROM upload_recovery r JOIN publishing_queue q ON r.queue_id=q.id WHERE q.channel_id=? ORDER BY r.queue_id',(channel,))]
            for r in rr: r['reason_category']=classify(r.pop('last_error',None))
            result['recovery_counts']=dict(Counter(r['state'] for r in rr)); result['recovery_recent']=rr[-50:]
            slots=[r for r in rr if utc(r.get('publish_at')) and utc(r['publish_at'])>now]; result['future_slots_reserved']=len(slots); result['future_slots_completed_confirmed']=sum(r['state']=='completed' and bool(r.get('schedule_confirmed')) for r in slots)
        if 'media_cleanup' in t: result['cleanup_completed']=c.execute('SELECT COUNT(*) FROM media_cleanup m JOIN publishing_queue q ON q.id=m.queue_id WHERE m.video_removed=1 AND m.archive_removed=1 AND q.channel_id=?',(channel,)).fetchone()[0]
        return result
    out['source_db']=read_db(Path(src.get('database_path','database/source_registry.db')),source_db)
    out['processing_db']=read_db(Path(proc.get('database_path','database/processing_queue.db')),processing_db)
    out['publishing_db']=read_db(Path(pub.get('database_path','database/publishing_queue.db')),publishing_db)
    # Import only the read-only storage calculation, not the application or workers.
    try:
        import sys
        sys.path.insert(0,str(root)); from pipeline.lifecycle import storage_stats
        from pipeline.lifecycle import scheduled_upload_limits
        if life.get('schedule') is True:
            limit,minutes=scheduled_upload_limits(config); out['settings'].update(scheduled_upload_limit=limit,scheduled_upload_interval_minutes=minutes)
        s=storage_stats(config); out['storage']={k:s[k] for k in ('media_gb','free_gb')}
    except Exception as e: out['storage']={'error_type':type(e).__name__}
    print(json.dumps(out,indent=2,ensure_ascii=True))

if __name__=='__main__': main()
