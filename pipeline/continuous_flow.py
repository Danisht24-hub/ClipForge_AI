"""Bounded laptop-first replenishment and read-only flow diagnostics."""
import json
import logging
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone, timedelta
from pathlib import Path

log = logging.getLogger(__name__)


def read_db(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=.35)
    conn.row_factory = sqlite3.Row
    return closing(conn)


def seconds_since(value, now=None):
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if dt.tzinfo is None: return None
        return max(0, int(((now or datetime.now(timezone.utc))-dt).total_seconds()))
    except (ValueError, TypeError, AttributeError): return None


def tail(path, size=16384):
    try:
        with Path(path).open('rb') as f:
            f.seek(max(0, Path(path).stat().st_size-size))
            return f.read(size).decode('utf-8', 'replace')
    except OSError: return ''


def stage_from_log(path):
    # Read the most recent bounded tail; never print raw download URLs or tokens.
    data = tail(path, 65536)
    markers = list(re.finditer(r'STAGE\s+[0-9][^\r\n]*', data))
    if markers:
        line = markers[-1][0].lower()
        if 'downloading' in line and '[Merger]' in data[markers[-1].end():]: return 'Merging'
        if 'verifying video metadata' in line: return 'Source verification'
        for token, stage in [('downloading','Download'),('metadata','Metadata'),('audio extraction','Audio extraction'),('transcription','Transcription'),('highlight','Highlight detection'),('render','Rendering'),('publishing','Handoff')]:
            if token in line: return stage
        if 'verifying' in line: return 'Source verification'
    if markers and 'generation report' in markers[-1][0].lower(): return 'Handoff'
    if not markers and '[TRANSCRIPTION]' in data: return 'Transcription'
    if not markers and '[Merger]' in data and data.rfind('[Merger]')>data.rfind('[download]'): return 'Merging'
    if not markers and '[download]' in data: return 'Download'
    return 'Processing (stage not recorded)'


def silence_limit(stage):
    return {'Source verification':300, 'Download':900, 'Merging':900, 'Audio extraction':900, 'Transcription':1800, 'Highlight detection':2700, 'Rendering':1800, 'Metadata':600, 'Handoff':600}.get(stage, 2700)


def replenish(worker, source, now=None):
    """Only after normal successful discovery. Never reset an existing job.

    Reserve at most one historical video per scan, 50 candidates maximum,
    with bounded queued work and disk/schedule guards.
    """
    from pipeline.lifecycle import admission, backlog_status, schedule_enabled
    from pipeline.processing_queue import ProcessingQueue
    from pipeline.backfill import promote
    from pipeline.youtube_discovery import YouTubeDiscoveryEngine
    from pipeline.source_errors import authentication_required
    config = worker.config
    if config.get('continuous_flow',{}).get('enabled',True) is not True: return 'Automatic backfill disabled'
    if not source.enabled or not source.reuse_authorized or not source.channel_id: return 'Source permission or identity missing'
    if not schedule_enabled(config) or not config.get('publishing',{}).get('auto_upload'): return 'Automatic scheduled publishing not enabled'
    gate=config.get('editing_v12',{}).get('pause_uploads',True)
    if getattr(worker,'live_config_path',None):
        import yaml
        current=yaml.safe_load(worker.live_config_path.read_text(encoding='utf-8-sig'))
        if current.get('youtube',{}).get('expected_channel_id')!=config.get('youtube',{}).get('expected_channel_id'): return 'Profile configuration changed; restart required'
        gate=current.get('editing_v12',{}).get('pause_uploads',True)
    if gate: return 'Upload gate paused'
    p = config.get('processing',{})
    if not p.get('enabled') or not p.get('auto_process') or not p.get('auto_enqueue'): return 'Automatic processing / enqueue disabled'
    allowed, reason = admission(config)
    if not allowed: return 'Storage protection: '+reason
    pub=config['publishing']; now=now or datetime.now(timezone.utc)
    with read_db(pub['database_path']) as conn:
        counts=dict(conn.execute('SELECT status,COUNT(*) FROM publishing_queue WHERE channel_id=? GROUP BY status',(pub.get('channel_id','default'),)).fetchall())
        # Approved items held for duplicates or already associated with an upload
        # recovery record must not starve replenishment of independent content.
        approved=[dict(r) for r in conn.execute("SELECT id,video_path,video_hash,source_url,channel_id,duration FROM publishing_queue WHERE channel_id=? AND status='approved' AND youtube_video_id IS NULL",(pub.get('channel_id','default'),))]
        held=set()
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='clip_fingerprints'").fetchone():
            for row in conn.execute('SELECT queue_id,matches FROM clip_fingerprints WHERE reviewed=0'):
                try:
                    if json.loads(row['matches']): held.add(row['queue_id'])
                except (ValueError,TypeError): held.add(row['queue_id'])
        rows=[]
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='upload_recovery'").fetchone():
            rows=[dict(r) for r in conn.execute('SELECT queue_id,state,publish_at,schedule_confirmed,destination_channel_id FROM upload_recovery')]
    coverage=backlog_status(config, rows, config.get('youtube',{}).get('expected_channel_id'), now)
    reserved_ids={r['queue_id'] for r in rows}
    def appears_ready(r):
        if r['id'] in held or r['id'] in reserved_ids or not Path(r['video_path']).is_file(): return False
        from pipeline.automation_policy import limits
        if config.get('automation_policy',{}).get('enabled') is True:
            lo,hi=limits(config)
            if not lo<=float(r.get('duration') or 0)<=hi+10: return False
        if config.get('editing_v12',{}).get('enabled') is True:
            from pipeline.intelligent_editing import evidence_path,EVIDENCE_VERSION
            try:
                e=json.loads(evidence_path(r['video_path']).read_text(encoding='utf-8'))
                if not (e.get('version')==EVIDENCE_VERSION and e.get('passed') is True and e.get('sha256')==r['video_hash'] and e.get('source_url')==r['source_url'] and e.get('channel')==r['channel_id']): return False
            except (OSError,ValueError,TypeError,AttributeError): return False
        return True
    ready=sum(1 for r in approved if appears_ready(r))
    if coverage['open'] <= ready: return 'Existing scheduled or approved supply covers open slots'
    if counts.get('pending_review',0)+counts.get('approved',0)>=60: return 'Local review/approved backlog safety cap reached (60); resolve held clips'
    queue=ProcessingQueue(p['database_path']); stats=queue.stats()
    if sum(stats.get(k,0) for k in ('pending','running','retry_wait'))>=2: return 'Processing queue already supplied'
    # Do not repeatedly probe a challenged source. Other authorized sources can run.
    with read_db(p['database_path']) as conn:
        last=conn.execute("SELECT error_message,updated_at FROM processing_jobs WHERE source_id=? AND status='failed' ORDER BY updated_at DESC LIMIT 1",(source.id,)).fetchone()
    if last and authentication_required(last['error_message']) and (seconds_since(last['updated_at'],now) or 0)<1800:
        return 'Source access challenge; historical scan deferred for 30 minutes'
    from pipeline.processing_scheduler import ProcessingScheduler
    scheduler=ProcessingScheduler(config,registry=worker.registry,queue=queue)
    authorized={s.id:s for s in worker.config_manager.load()}
    if any(scheduler.evaluate_candidate(v,authorized.get(v['source_id']))[0] and not queue.get_job_by_video(v['video_id'],v['platform']) for v in worker.registry.get_videos(status='discovered',limit=100)):
        return 'Newly discovered work awaiting scheduler'
    # Respect one expanded discovery per source per 15 minutes, including failures.
    stamp=getattr(worker,'_flow_scan',{})
    worker._flow_scan=stamp
    if time.monotonic()-stamp.get(source.id,-1e9)<900: return 'Historical scan cooldown (15 min)'
    stamp[source.id]=time.monotonic()
    engine=YouTubeDiscoveryEngine(max_videos=50,request_timeout=worker.settings.get('request_timeout_seconds',30))
    ids=promote(config,worker.registry,queue,source,limit=1,discovery=engine,now=now,include_unregistered=True)
    return 'Historical backfill released '+', '.join(ids) if ids else 'No unused eligible source video in latest 50; add authorized sources or local media'


def source_issue(error):
    """Classify only; never surface raw URLs or credentials."""
    from pipeline.source_errors import authentication_required
    if authentication_required(error): return 'Source authentication required; check authorized access'
    err=str(error).lower()
    for keys, message in (
        (('429','too many requests','rate limit'), 'Source rate limited; wait for retry'),
        (('timed out','timeout','connection','dns','resolve host','network','name resolution'), 'Source network failure; worker will retry'),
        (('403','forbidden','private video','age-restricted'), 'Source access restricted; check permissions'),
        (('tab unavailable','does not have a','no valid video','no playlist'), 'Requested source video types unavailable; check source settings'),
        (('identity mismatch',), 'Source channel identity mismatch; verify configured channel'),
        (('certificate','ssl'), 'Source TLS verification failed; check system clock and certificates'),
        (('not available','not found','unavailable'), 'Source unavailable; verify the configured channel'),
    ):
        if any(key in err for key in keys): return message
    return 'Source check failed; inspect local source log and verify authorized access'


def source_retry_warnings(config):
    """Return current source failures, or None if persistent state is unavailable."""
    import yaml
    from pipeline.source_config import SourceConfigManager
    from pipeline.local_source_policy import local_only
    if local_only(config): return []
    section=config.get('source_monitor',{})
    if not section.get('enabled'): return []
    try:
        sources=SourceConfigManager(section.get('sources_file','sources.yaml')).load()
        enabled=[s for s in sources if s.enabled and s.reuse_authorized]
        if not enabled: return ['No enabled, reuse-authorized sources; check source settings']
        with read_db(section.get('database_path','database/source_registry.db')) as con:
            states={r['source_id']:r for r in con.execute('SELECT source_id,consecutive_failures,last_error,next_retry_at FROM source_retry_states')}
        result=[]
        for n, source in enumerate(enabled,1):
            row=states.get(source.id)
            if row and row['consecutive_failures']:
                msg=f"Enabled source {n}: {source_issue(row['last_error'])} ({row['consecutive_failures']} consecutive failures)"
                stamp=row['next_retry_at'] or ''
                if re.fullmatch(r'[0-9T:+.Z-]{10,40}',stamp):
                    msg+='; retry eligible '+stamp
                result.append(msg)
        return result
    except (OSError,ValueError,TypeError,sqlite3.Error,yaml.YAMLError):
        return None


def flow_warnings(app, status, counts, processing, active, schedule, services):
    """Fast read-only diagnostics; separate observed failures from inferred idle state."""
    warnings=[]
    def add(stage, reason, level='warning'):
        warnings.append(dict(stage=stage,reason=reason,level=level))
    if status not in ('running','degraded'): add('Automation', 'Profile is '+status+'; check startup / heartbeat', 'error')
    for name,value in services.items():
        if value in ('error','failed','restart_wait','backoff','unhealthy','startup_failed','shutdown_failed'):
            add(name.replace('_',' '), 'Service reports '+value,'error')
    if app.config.get('editing_v12',{}).get('pause_uploads',True): add('Upload gate','Paused; local automatic review can continue; explicit resume required for uploads')
    if app.pub.get('auto_upload') is not True: add('Upload','Automatic upload is disabled')
    if schedule and schedule['open'] and not counts.get('approved') and not any(processing.get(k) for k in ('pending','running','retry_wait')):
        add('Content supply',f"{schedule['open']} open scheduling slots, no approved clips or queued processing; checking historical sources")
    if schedule and schedule.get('unconfirmed'): add('YouTube reconciliation',f"{schedule['unconfirmed']} unconfirmed slot(s); verify remote video identity before retrying")
    try:
        with read_db(app.pub['database_path']) as con:
            columns={r[1] for r in con.execute('PRAGMA table_info(upload_recovery)')}
            if 'visibility_hold' in columns:
                holds=[r[0] for r in con.execute("SELECT queue_id FROM upload_recovery WHERE visibility_hold=1 AND destination_channel_id=? ORDER BY queue_id LIMIT 10",(app.config.get('youtube',{}).get('expected_channel_id'),))]
                if holds: add('YouTube safety hold','Unexpected upload visibility for queue '+', '.join(map(str,holds))+'; check exact video in Studio; new uploads paused until confirmed','error')
    except (OSError,sqlite3.Error,KeyError,TypeError): pass
    if counts.get('pending_review'): add('Quality / provenance',f"{counts['pending_review']} clips awaiting eligibility; inspect held clips in Dashboard & review")
    try:
        with read_db(app.processing.database_path) as con:
            failures=con.execute("SELECT id,error_message,updated_at FROM processing_jobs WHERE status='failed' ORDER BY updated_at DESC LIMIT 2").fetchall()
            running=con.execute("SELECT id,claim_token,heartbeat_at,started_at FROM processing_jobs WHERE status='running' ORDER BY id LIMIT 1").fetchone()
        from pipeline.source_errors import authentication_required
        with read_db(app.processing.database_path) as con:
            storage_wait=con.execute("SELECT id,error_message,next_attempt_at FROM processing_jobs WHERE status='retry_wait' AND error_message LIKE 'Storage protection:%' ORDER BY updated_at DESC LIMIT 1").fetchone()
        if storage_wait:
            add('Processing storage wait',f"Job #{storage_wait['id']}: storage threshold interrupted the attempt; failure budget preserved; next eligible retry {storage_wait['next_attempt_at']}",'warning')
        for row in failures:
            err=row['error_message'] or ''
            if authentication_required(err): reason='Source authentication challenge; use authorized access or another source'
            elif 'timeout' in err.lower() or 'no progress' in err.lower(): reason='Processing timeout / no progress; retry policy applies'
            elif 'unicodeencodeerror' in err.lower() or 'charmap' in err.lower(): reason='Windows text encoding failure; retry after UTF-8 upgrade'
            elif 'storage' in err.lower(): reason='Storage protection interrupted processing'
            else: reason='Job failed; see processing log for details'
            add('Source / processing history',f"Job #{row['id']}: {reason} (recorded {row['updated_at']})",'info' if active or processing.get('completed') else 'warning')
        if running:
            age=seconds_since(running['heartbeat_at'] or running['started_at'])
            if age is not None and age>int(app.proc.get('stale_job_timeout_seconds',180)):
                add('Processing recovery',f"Job #{running['id']} has a stale heartbeat ({age}s); recovery requires exclusive worker lock",'error')
            token=running['claim_token'] or ''
            if re.fullmatch(r'[A-Za-z0-9_-]{1,100}',token):
                path=Path(app.proc.get('log_directory','logs/processing'))/f"job_{running['id']}_{token}.log"
                if path.is_file():
                    idle=max(0,int(time.time()-path.stat().st_mtime)); stage=stage_from_log(path)
                    if idle>=silence_limit(stage): add(stage,f"Job #{running['id']} has emitted no log progress for {idle//60} min; watchdog will check it",'error')
    except (OSError,sqlite3.Error,ValueError,TypeError,AttributeError): add('Processing diagnostics','Queue status temporarily unavailable')
    # Use only known, bounded messages; do not expose raw API responses or credentials.
    source_log=Path(app.orch.get('log_directory','logs/orchestrator'))/'source_monitor.log'
    pub_log=Path(app.orch.get('log_directory','logs/orchestrator'))/'publishing_worker.log'
    # Profile paths may differ from orchestrator.log_directory in older profiles.
    root=Path(app.proc.get('log_directory','logs/processing')).parent/'orchestrator'
    if not source_log.is_file(): source_log=root/'source_monitor.log'
    if not pub_log.is_file(): pub_log=root/'publishing_worker.log'
    current_source_warnings=source_retry_warnings(app.config)
    for message in current_source_warnings or []: add("Source discovery",message)
    for line in reversed(tail(source_log).splitlines()):
        if "Source=" in line and "Discovered=" in line: break
        if 'Source ' in line and ' failed:' in line:
            if current_source_warnings is None and schedule and schedule['open']: add('Source discovery',source_issue(line))
            break
        if 'Flow backfill:' in line:
            msg=line.split('Flow backfill:',1)[1].strip()
            if not msg.startswith('Historical backfill released') and schedule and schedule['open'] and not counts.get('approved') and not any(processing.get(k) for k in ('pending','running','retry_wait')):
                add('Historical backfill',msg[:180])
            break
    if counts.get('pending_review') or counts.get('approved'):
        for line in reversed(tail(pub_log).splitlines()):
            if 'still held:' in line:
                if not counts.get('pending_review'): continue
                if 'verified source report' in line: reason='Verified source report / replacement link missing'
                elif 'visual' in line or 'readable' in line: reason='Visual verification failed'
                elif 'duplicate' in line.lower(): reason='Duplicate review required'
                elif 'Content remains uncertain' in line: reason='Content remains uncertain; preview required'
                elif 'niche' in line.lower(): reason='Content does not match configured channel niche'
                elif 'manual review' in line.lower(): reason='Manual review required'
                else: reason='Eligibility check refused; see clip review details'
                match=re.search(r'Clip (\d+) still held:',line)
                add('Clip eligibility',f"Last logged hold: clip #{match[1] if match else '?'} — {reason}"); break
            if 'Flow publishing:' in line:
                result=line.split('Flow publishing:',1)[1].strip().split()[0]
                if result in ('invalid_clip','authorization_blocked','authorization_error','duplicate_assessment_error','storage_error','recovery_error','editing_evidence_hold'):
                    add('Publishing', 'Last blocked result: '+result.replace('_',' '));break
    # Last meaningful transport state, not the entire raw API error.
    for line in reversed(tail(pub_log).splitlines()):
        if 'Upload completed:' in line or 'Network connectivity verified' in line: break
        if 'Flow publishing:' in line:
            result=line.split('Flow publishing:',1)[1].strip().split()[0]
            meanings={'network_error':'Network unavailable; retrying with backoff','auth_error':'YouTube authorization failed; check saved connection','api_error':'YouTube API request failed; check connection / quota','config_error':'Destination configuration invalid','visibility_mismatch':'YouTube visibility or schedule differs; inspect Studio before retry','cooldown':'Upload cooldown or daily limit; worker will retry','upload_limit_cooldown':'YouTube remote upload limit reached; pausing before retry','schedule_review_required':'Remote schedule mismatch; existing reservation retained; independent uploads continue','schedule_full':'Future scheduling window full','worker_busy':'Another publishing worker holds the lock'}
            if result=='editing_review_pause':
                parts=line.split('Flow publishing:',1)[1].strip().split()
                reason=parts[1] if len(parts)>1 else ''
                gate_messages={'privacy':'Privacy consent or local policy refused upload','disabled':'Publishing disabled in saved configuration','source_policy':'Source policy changed; restart profile','youtube':'Destination settings changed; restart profile','publishing':'Queue settings changed; restart profile','processing':'Processing paths changed; restart profile','source_monitor':'Source paths changed; restart profile','schedule':'Scheduling settings changed; restart profile','visibility':'Visibility settings changed; restart profile','invalid_config':'Saved configuration invalid or temporarily unreadable'}
                if app.config.get('editing_v12',{}).get('pause_uploads',True):
                    pass  # Already shown as current gate status above.
                elif reason!='paused':
                    add('Upload / schedule',gate_messages.get(reason,'Earlier upload refusal; gate now open in saved settings; check next worker cycle'))
                break
            if result=='cooldown':
                recent=tail(pub_log).splitlines()
                relevant=next((l for l in reversed(recent) if 'Daily upload limit reached' in l or 'Upload cooldown active.' in l), '')
                if 'Daily upload limit reached' in relevant: meanings['cooldown']='Rolling 24-hour upload limit reached; waits for budget renewal'
                elif 'Upload cooldown active.' in relevant: meanings['cooldown']='Upload cooldown active; next eligible clip will be retried'
            if result in meanings: add('Upload / schedule',meanings[result],'info' if result in ('cooldown','schedule_full','worker_busy') else 'warning')
            break
        if 'No eligible publishing jobs' in line: break
    proc_log=root/'processing_worker.log'
    for line in reversed(tail(proc_log).splitlines()):
        if 'Automatic processing paused:' in line:
            # Do not display a recovered storage warning as current. Cache the
            # filesystem check for dashboard polling.
            cached=getattr(app,'_flow_admission_cache',None)
            if not cached or time.monotonic()-cached[0]>=30:
                from pipeline.lifecycle import admission
                try: result=admission(app.config)
                except (OSError,ValueError,TypeError): result=(False,'Storage settings unavailable')
                cached=(time.monotonic(),result);app._flow_admission_cache=cached
            if not cached[1][0]: add('Processing admission',cached[1][1],'error')
            break
        if 'Shared processing resource busy' in line:
            if processing.get('pending') or processing.get('retry_wait'): add('Processing resource','Waiting for the other profile to release shared processing lock','info')
            break
        if 'No processing jobs available' in line or 'Claimed job' in line: break
    if not app.config.get('lifecycle',{}).get('cleanup') and app.config.get('lifecycle',{}).get('protect'):
        add('Storage','Verified automatic cleanup is disabled; enable it in Storage settings')
    return warnings[:16]
