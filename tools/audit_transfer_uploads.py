"""Read-only local queue audit. No API calls, token reads, locks, or database writes."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

from pipeline.channel_lifecycle import configurations, read_config, local_path
from pipeline.lifecycle import schedule_enabled, scheduled_upload_limits, utc, IST


def timestamp(value):
    try: return utc(value)
    except (ValueError, TypeError, AttributeError): return None


def query(path, sql):
    if not path.is_file(): return []
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=5)) as con:
        con.row_factory=sqlite3.Row
        con.execute('PRAGMA query_only=ON')
        return [dict(r) for r in con.execute(sql)]


def audit(root):
    now=datetime.now(timezone.utc)
    destinations={}; warnings=0
    for name,path in configurations(root).items():
        if path.name!='config.yaml': continue
        c=read_config(path); p=c.get('publishing',{}); proc=c.get('processing',{}); l=c.get('lifecycle',{})
        print(f'\n=== {name} ===')
        channel=c.get('youtube',{}).get('expected_channel_id')
        if channel and channel in destinations:
            print('WARNING: duplicate configured destination with',destinations[channel]); warnings+=1
        if channel: destinations[channel]=name
        try:
            scheduled=schedule_enabled(c) if p.get('auto_upload') is True else False
            count,minutes=scheduled_upload_limits(c) if scheduled else (int(p.get('max_uploads_per_day',3)),float(p.get('upload_interval_hours',4))*60)
            print('Upload enabled:',p.get('auto_upload') is True,'| paused:',c.get('editing_v12',{}).get('pause_uploads',False))
            print(f'Scheduled mode: {scheduled} | upload budget: {count}/24h | minimum upload interval: {minutes:g} min')
            if scheduled: print('Public release times (IST):',', '.join(l.get('publish_times',['10:00','14:00','18:00'])))
        except (ValueError,TypeError) as exc:
            print('WARNING: invalid scheduling configuration:',type(exc).__name__); warnings+=1
        db=local_path(root,proc.get('database_path','database/processing_queue.db'))
        try:
            jobs=query(db,"SELECT id,status,heartbeat_at,started_at,updated_at FROM processing_jobs WHERE status IN ('running','pending','retry_wait') ORDER BY id")
            print('Processing:',dict(Counter(j['status'] for j in jobs)))
            for j in jobs:
                if j['status']=='running':
                    stamp=timestamp(j['heartbeat_at'] or j['started_at'] or j['updated_at'])
                    age=int((now-stamp).total_seconds()) if stamp else None
                    print(f"  Running job #{j['id']}: heartbeat age {age if age is not None else 'unknown'} s (not proof of a live process)")
        except sqlite3.Error as exc:
            print('Processing inspection unavailable:',type(exc).__name__); warnings+=1
        db=local_path(root,p.get('database_path','database/publishing_queue.db'))
        try:
            rows=query(db,"SELECT q.id,q.status,q.channel_id,q.youtube_video_id,q.updated_at,r.state,r.publish_at,r.schedule_confirmed,r.completed_at,r.destination_channel_id FROM publishing_queue q LEFT JOIN upload_recovery r ON q.id=r.queue_id ORDER BY q.id")
        except sqlite3.Error as exc:
            print('Publishing inspection unavailable:',type(exc).__name__); warnings+=1;continue
        print('Publishing queue:',dict(Counter(r['status'] for r in rows)))
        active=[r for r in rows if r['status']=='uploading' or r['state']=='uploading']
        print('Recorded uploading queue IDs:',[r['id'] for r in active])
        if len(active)>1:
            print('WARNING: multiple uploading records in one profile. May include interrupted sessions; investigate before retrying.');warnings+=1
        reservations={}; remote={}; recent=[]
        for r in rows:
            slot=timestamp(r['publish_at'])
            if slot and r['state']!='failed':
                reservations.setdefault(slot,[]).append(r['id'])
            if r['youtube_video_id']:
                remote.setdefault(r['youtube_video_id'],[]).append(r['id'])
            completed=timestamp(r['completed_at'] or r['updated_at'])
            if r['status'] in ('uploaded','published') and r['youtube_video_id'] and completed and completed>=now-timedelta(hours=24):
                recent.append((completed,r,slot))
        for slot,ids in sorted(reservations.items()):
            if len(ids)>1:
                print('WARNING: same-profile reserved release collision',slot.astimezone(IST).isoformat(),ids);warnings+=1
        for ids in remote.values():
            if len(ids)>1:
                print('WARNING: same remote video ID referenced by multiple queue records',ids);warnings+=1
        print('Recent recorded uploads (last 24h, IST):')
        for completed,r,slot in sorted(recent,key=lambda x:x[0]):
            print(f"  #{r['id']} uploaded {completed.astimezone(IST).isoformat(timespec='seconds')} | release {slot.astimezone(IST).isoformat(timespec='seconds') if slot else 'not recorded'} | confirmed {bool(r['schedule_confirmed'])}")
        if not recent: print('  none recorded')
    print(f'\nAudit warnings: {warnings}. Local snapshots only, not proof of concurrent network transfers or remote release times. No data modified.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project',type=Path,default=Path.cwd())
    audit(parser.parse_args().project.resolve())
