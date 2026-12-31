"""Persistent YouTube scheduling and conservative disk retention for automation.
No local media is removed merely because a queue row says uploaded.
"""
import math
import os
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30), "IST")
GIB = 1024**3
MEDIA = {'.mp4','.mkv','.webm','.mov','.avi','.m4v','.wav','.mp3','.aac','.m4a','.flac','.opus','.ogg','.part','.tmp'}


def schedule_zone(config):
    """Legacy profiles retain IST. Invalid/unavailable zones fail closed."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    name=config.get('lifecycle',{}).get('publish_timezone','Asia/Kolkata')
    if not isinstance(name,str) or not name or len(name)>100:
        raise ValueError('Invalid publishing timezone')
    if name=='Asia/Kolkata': return IST
    if name=='UTC': return timezone.utc
    try: return ZoneInfo(name)
    except (ValueError,ZoneInfoNotFoundError, OSError):
        raise ValueError('Publishing timezone unavailable; choose UTC or Asia/Kolkata, or install IANA tzdata.') from None


def slot_utc(day, time_text, zone):
    """One slot per wall-clock time. Skip DST gaps; choose first fold."""
    h,m=map(int,time_text.split(':'))
    wall=datetime(day.year,day.month,day.day,h,m)
    candidate=wall.replace(tzinfo=zone,fold=0).astimezone(timezone.utc)
    if candidate.astimezone(zone).replace(tzinfo=None)!=wall: return None
    return candidate


def settings(config):
    p = config.get('lifecycle', {})
    times = p.get('publish_times', ['10:00','14:00','18:00'])
    if not isinstance(times, list) or not 1 <= len(times) <= 3 or len(set(times)) != len(times) or any(not isinstance(t,str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',t) for t in times):
        raise ValueError('Choose 1–3 distinct HH:MM publishing times (local timezone).')
    schedule_zone(config)
    days = int(p.get('backlog_days',7)); free = float(p.get('min_free_gb',20)); cap = float(p.get('max_media_gb',30))
    if not 1<=days<=8 or not math.isfinite(free) or not 1<=free<=1000 or not math.isfinite(cap) or not 1<=cap<=1000:
        raise ValueError('Invalid storage or backlog limits.')
    return dict(schedule=p.get('schedule') is True, cleanup=p.get('cleanup') is True,
                protect=p.get('protect') is True, publish_times=sorted(times),backlog_days=days,min_free_gb=free,max_media_gb=cap)


def scheduled_upload_limits(config):
    """Independent transport budget, with backward-compatible defaults."""
    p=config.get('lifecycle',{}); pub=config.get('publishing',{})
    count=float(p.get('scheduled_uploads_per_day',pub.get('max_uploads_per_day',3)))
    minutes=float(p.get('scheduled_upload_interval_minutes',float(pub.get('upload_interval_hours',4))*60))
    if not math.isfinite(count) or not count.is_integer() or not 1<=count<=24:
        raise ValueError('Scheduled upload limit must be 1–24 per rolling 24 hours.')
    if not math.isfinite(minutes) or not 1<=minutes<=10080:
        raise ValueError('Scheduled upload interval must be 1–10080 minutes.')
    return int(count), minutes


def upload_budget(history, count, minutes, now=None):
    """A rolling 24-hour transport budget, independent of release timestamps."""
    now=now or datetime.now(timezone.utc)
    history=sorted(history,reverse=True)
    if sum(t>=now-timedelta(hours=24) for t in history)>=count:
        return False, 'Daily upload limit reached'
    if history:
        remaining=timedelta(minutes=minutes)-(now-history[0])
        if remaining>timedelta(0):
            return False, f'Upload cooldown active. Remaining: {remaining}'
    return True, 'Upload allowed'


def backlog_status(config, rows, channel, now=None):
    """Local reservation coverage; not a live YouTube visibility check."""
    now=now or datetime.now(timezone.utc); p=settings(config)
    zone=schedule_zone(config)
    local=now.astimezone(zone)
    wanted=set()
    for i in range(p['backlog_days']):
        day=local.date()+timedelta(days=i)
        for t in p['publish_times']:
            dt=slot_utc(day,t,zone)
            if dt is None: continue
            if dt>now+timedelta(minutes=15): wanted.add(dt)
    relevant=[r for r in rows if r.get('destination_channel_id')==channel and r.get('publish_at')]
    reserved={utc(r['publish_at']) for r in relevant}
    confirmed={utc(r['publish_at']) for r in relevant if r.get('state')=='completed' and r.get('schedule_confirmed')}
    direct_days=[utc(r['completed_at']).astimezone(zone).date() for r in rows if r.get('destination_channel_id')==channel and not r.get('publish_at') and r.get('privacy_status')=='public' and r.get('completed_at')]
    open_count=sum(min(sum(x.astimezone(zone).date()==day for x in wanted-reserved),max(0,len(p['publish_times'])-direct_days.count(day)-sum(x.astimezone(zone).date()==day for x in reserved))) for day in {x.astimezone(zone).date() for x in wanted})
    return dict(target=len(wanted),reserved=len(wanted&reserved),confirmed=len(wanted&confirmed),
                open=open_count,unconfirmed=len((wanted&reserved)-confirmed),
                missed_unconfirmed=sum(utc(r['publish_at'])<=now and not (r.get('state')=='completed' and r.get('schedule_confirmed')) for r in relevant))


def schedule_enabled(config):
    if not settings(config)['schedule']: return False
    # Emergency stop / review mode must not create schedules.
    if config.get('automation_policy',{}).get('mode') != 'automatic_public': return False
    from pipeline.automation_policy import publishing_privacy
    if publishing_privacy(config) != 'public': raise ValueError('Scheduling requires public consent.')
    if config.get('lifecycle',{}).get('schedule_channel') != config.get('youtube',{}).get('expected_channel_id'):
        raise ValueError('Scheduling requires channel-bound consent.')
    return True


def utc(value):
    dt=datetime.fromisoformat(value.replace('Z','+00:00'))
    if dt.tzinfo is None: raise ValueError('Timezone required')
    return dt.astimezone(timezone.utc)


def choose_slot(config, recovery, channel, now=None):
    """Reserve by persisting the returned slot in begin_attempt before upload starts.
    The publishing worker holds its exclusive application lock throughout.
    All historical reservations are kept, including uncertain uploads.
    """
    p=settings(config); now=now or datetime.now(timezone.utc)
    rows=[r for r in recovery.get_states() if r.get('destination_channel_id')==channel]
    occupied={utc(r['publish_at']) for r in rows if r.get('publish_at')}
    zone=schedule_zone(config)
    direct_days=[utc(r['completed_at']).astimezone(zone).date() for r in rows if not r.get('publish_at') and r.get('privacy_status')=='public' and r.get('completed_at')]
    day_limit=len(p['publish_times'])  # release slots are independent of upload throughput
    local=now.astimezone(zone)
    for i in range(p['backlog_days']):
        day=local.date()+timedelta(days=i)
        if direct_days.count(day)+sum(x.astimezone(zone).date()==day for x in occupied)>=day_limit: continue
        for t in p['publish_times']:
            dt=slot_utc(day,t,zone)
            if dt is None: continue
            if dt>now+timedelta(minutes=15) and dt not in occupied:
                return dt.isoformat()
    return None


def roots(config):
    proc=config.get('processing',{}); pub=config.get('publishing',{}); paths=config.get('pipeline',{}).get('paths',{})
    root=config.get('_root')
    if not root:
        for candidate in (pub.get('storage_directory'), proc.get('workspace_directory'), pub.get('database_path')):
            if candidate and Path(candidate).is_absolute():
                root=Path(candidate).resolve().parent.parent
                break
    base=Path(root).resolve() if root else Path.cwd()
    raw_paths=(proc.get('workspace_directory','data/processing'),pub.get('storage_directory','output/publishing_store'),paths.get('clips','output/clips'),paths.get('audio','data/audio'),config.get('ingestion',{}).get('download_directory','data/raw'), 'data/creator_jobs','data/creator_assets')
    return [(base/p if not Path(p).is_absolute() else Path(p)).resolve() for p in raw_paths]


def walk_files(root):
    if not root.is_dir() or root.is_symlink() or is_junction(root): return
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:]=[d for d in dirs if not (Path(directory)/d).is_symlink() and not is_junction(Path(directory)/d)]
        for name in files:
            p=Path(directory)/name
            if p.is_symlink() or is_junction(p): continue
            try:
                if p.is_file(): yield p
            except OSError: continue


def is_junction(path):
    # Python 3.11 has no pathlib.is_junction; Windows reparse points are unsafe.
    try: return bool(getattr(path.lstat(),'st_file_attributes',0)&0x400)
    except OSError: return True


def is_media(path):
    name=Path(path).name.lower()
    return Path(path).suffix.lower() in MEDIA or bool(re.search(r'\.part(?:-frag\d+)?(?:\.part)?$',name))


def media_usage(directories):
    """Count distinct physical files (including checkpoint hardlinks) once."""
    seen=set(); total=0; free=[]
    for root in directories:
        root=Path(root)
        parent=root
        while not parent.exists() and parent!=parent.parent: parent=parent.parent
        free.append(shutil.disk_usage(parent).free)
        for p in walk_files(root):
            if not is_media(p): continue
            try:
                st=p.stat()
                key=(st.st_dev,st.st_ino) if st.st_ino else str(p.absolute())
                if key in seen: continue
                seen.add(key); total+=st.st_size
            except OSError: continue
    return dict(media_bytes=total,free_bytes=min(free) if free else 0,media_gb=round(total/GIB,2),free_gb=round(min(free)/GIB,2) if free else 0)


def storage_stats(config):
    return media_usage(roots(config))


def shared_storage_stats(config):
    import yaml
    root=Path(__file__).resolve().parents[1]
    shared_roots=set(roots(config))
    from pipeline.channel_lifecycle import configurations
    for path in configurations(root).values():
        if path.is_file():
            shared_roots.update(roots(yaml.safe_load(path.read_text(encoding='utf-8-sig'))))
    return media_usage(shared_roots)


def admission(config):
    p=settings(config)
    if not p['protect']: return True,''
    s=storage_stats(config)
    if s['free_bytes']<p['min_free_gb']*GIB: return False,'Minimum free disk space reached'
    if s['media_bytes']>=p['max_media_gb']*GIB: return False,'Media storage budget reached'
    opts=config.get('editing_v12',{})
    if opts.get('enabled') is True:
        cap=float(opts.get('shared_media_gb',30))
        if not math.isfinite(cap) or not 1<=cap<=1000: return False,'Invalid shared media budget'
        try: shared=shared_storage_stats(config)
        except Exception: return False,'Cannot validate shared profile storage settings'
        if shared['media_bytes']>=cap*GIB: return False,'Shared multi-channel media storage budget reached'
    return True,''


def scoped_file(path,root):
    """No symlinks/reparse points, and no paths outside dedicated roots."""
    p=Path(path).absolute(); root=Path(root).absolute()
    if not p.is_relative_to(root) or p==root or p.resolve()!=p or root.resolve()!=root: return False
    for part in (p,*p.parents):
        if part.is_symlink() or is_junction(part): return False
        if part==root: return p.is_file()
    return False


def confirmed_remote(item, row, now=None, processed=True):
    now=now or datetime.now(timezone.utc)
    s=item.get('status',{})
    if item.get('id')!=row.get('youtube_video_id') or item.get('snippet',{}).get('channelId')!=row.get('destination_channel_id') or s.get('uploadStatus') not in ({'processed'} if processed else {'uploaded','processed'}): return False
    if row.get('publish_at'):
        planned=utc(row['publish_at'])
        if s.get('privacyStatus')=='public': return planned<=now
        try: return s.get('privacyStatus')=='private' and utc(s['publishAt'])==planned and planned>now
        except (ValueError,KeyError,TypeError): return False
    requested=row.get('privacy_status','private')
    return s.get('privacyStatus')==requested or (requested=='private' and s.get('privacyStatus')=='public')


def inspect_future_schedules(api, recovery, channel, now=None):
    """Read-only remote check of known future completed uploads. Never re-upload.
    A missing or changed remote reservation requires review in YouTube Studio.
    """
    now=now or datetime.now(timezone.utc)
    rows=[r for r in recovery.get_states('completed') if r.get('destination_channel_id')==channel and r.get('publish_at') and utc(r['publish_at'])>now]
    matched=[]; mismatched=[]
    for i in range(0,len(rows),50):
        batch=rows[i:i+50]
        ids=[r['youtube_video_id'] for r in batch if r.get('youtube_video_id')]
        items={}
        if ids:
            remote=api.videos().list(part='snippet,status',id=','.join(ids)).execute()
            items={v['id']:v for v in remote.get('items',[])}
        for row in batch:
            target=matched if confirmed_remote(items.get(row.get('youtube_video_id'),{}),row,now,processed=False) else mismatched
            target.append(row['queue_id'])
    return dict(matched=matched,mismatched=mismatched)


def confirm_schedules(api,recovery,channel):
    """Check unresolved completed reservations before another scheduled upload."""
    rows=[r for r in recovery.get_states('completed') if r.get('publish_at') and not r.get('schedule_confirmed') and r.get('destination_channel_id')==channel]
    all_confirmed=True
    for i in range(0,len(rows),50):
        batch=rows[i:i+50]
        ids=[r['youtube_video_id'] for r in batch if r.get('youtube_video_id')]
        remote=api.videos().list(part='snippet,status',id=','.join(ids)).execute() if ids else {'items':[]}
        items={v['id']:v for v in remote.get('items',[])}
        for row in batch:
            if not confirmed_remote(items.get(row.get('youtube_video_id'),{}),row,processed=False):
                all_confirmed=False
                continue
            with recovery.connect() as c:
                c.execute('UPDATE upload_recovery SET schedule_confirmed=1 WHERE queue_id=? AND state="completed"',(row['queue_id'],))
    return all_confirmed


def verify_visibility_holds(api, recovery, channel, now=None, *, min_delete_age_seconds=300):
    """Clear a new-upload visibility stop only on exact remote confirmation or
    corroborated deletion by the authenticated destination channel.

    API errors, permission errors, unowned channels, uncorroborated new-upload
    propagation delays, and still-mismatched videos retain the hold and original
    reservation. Never mutate YouTube or open a replacement upload session, and
    never clear from local policy edits.
    """
    rows=[r for r in recovery.get_states('completed') if r.get('visibility_hold') and r.get('destination_channel_id')==channel]
    if not rows: return True
    now=now or datetime.now(timezone.utc)
    clear_confirmed=[]
    delete_candidates=[]
    for i in range(0,len(rows),50):
        batch=rows[i:i+50]
        ids=[r['youtube_video_id'] for r in batch if r.get('youtube_video_id')]
        data=api.videos().list(part='snippet,status',id=','.join(ids)).execute() if ids else {'items':[]}
        if not isinstance(data,dict) or not isinstance(data.get('items'),list):
            raise RuntimeError('Unexpected YouTube videos response while verifying visibility holds.')
        items={v['id']:v for v in data.get('items',[]) if isinstance(v,dict) and v.get('id')}
        for row in batch:
            vid=row.get('youtube_video_id')
            if not vid:
                continue
            item=items.get(vid)
            if item is None:
                stamp=None
                for field in ('completed_at','updated_at','created_at'):
                    if row.get(field):
                        try:
                            stamp=utc(row[field])
                            break
                        except (ValueError,TypeError,AttributeError):
                            pass
                if stamp is None or (now-stamp).total_seconds()<float(min_delete_age_seconds):
                    continue
                delete_candidates.append((row['queue_id'],vid))
                continue
            if not confirmed_remote(item,row,now,processed=False): continue
            if not row.get('publish_at') and item['status'].get('privacyStatus')!=row.get('privacy_status','private'): continue
            clear_confirmed.append((row['queue_id'],vid))
    clear_deleted=[]
    if delete_candidates:
        if not callable(getattr(api,'channels',None)):
            raise RuntimeError('Authenticated channel ownership lookup unavailable while verifying deletion.')
        ch=api.channels().list(part='id,contentDetails',mine=True).execute()
        if not isinstance(ch,dict) or not isinstance(ch.get('items'),list):
            raise RuntimeError('Unexpected YouTube channels response while verifying deletion.')
        owned_items=[c for c in ch.get('items',[]) if isinstance(c,dict)]
        owned={c.get('id') for c in owned_items}
        if channel not in owned:
            raise RuntimeError('Authenticated channel does not match held destination channel.')
        # If the uploads playlist is available and still lists any video ID, retain hold (contradictory state).
        playlist_ids=set()
        match_channel=next((c for c in owned_items if c.get('id')==channel),{})
        uploads_pl=(match_channel.get('contentDetails') or {}).get('relatedPlaylists',{}).get('uploads')
        if uploads_pl and callable(getattr(api,'playlistItems',None)):
            pl_data=api.playlistItems().list(part='contentDetails',playlistId=uploads_pl,maxResults=50).execute()
            if isinstance(pl_data,dict) and isinstance(pl_data.get('items'),list):
                playlist_ids={e.get('contentDetails',{}).get('videoId') for e in pl_data['items'] if isinstance(e,dict)}
        clear_deleted=[(qid,vid) for qid,vid in delete_candidates if vid not in playlist_ids]
    with recovery.connect() as con:
        for qid,vid in clear_confirmed:
            con.execute("UPDATE upload_recovery SET visibility_hold=0 WHERE queue_id=? AND youtube_video_id=? AND state='completed'",(qid,vid))
        for qid,vid in clear_deleted:
            con.execute(
                "UPDATE upload_recovery SET visibility_hold=0, last_error=? WHERE queue_id=? AND youtube_video_id=? AND state='completed'",
                ('Visibility hold cleared after confirmed remote deletion.',qid,vid)
            )
    return (len(clear_confirmed)+len(clear_deleted))==len(rows)


class Cleanup:
    """Call under the publishing worker lock. No generic recursive deletion."""
    def __init__(self, config, queue, recovery):
        from pipeline.channel_lifecycle import local_path
        self.config=config; self.queue=queue; self.recovery=recovery
        self.workspace=local_path(Path.cwd(), config.get('processing',{}).get('workspace_directory','data/processing'))
        self.archive=local_path(Path.cwd(), config.get('publishing',{}).get('storage_directory','output/publishing_store'))
        with queue.connect() as c:
            c.execute('CREATE TABLE IF NOT EXISTS media_cleanup (queue_id INTEGER PRIMARY KEY, verified_at TEXT NOT NULL, video_removed INTEGER NOT NULL DEFAULT 0, archive_removed INTEGER NOT NULL DEFAULT 0)')

    def candidates(self):
        channel=self.config.get('publishing',{}).get('channel_id','default'); cid=self.config.get('youtube',{}).get('expected_channel_id')
        if not cid: return []
        # Only automatic processing workspaces qualify. Never delete Creator Studio originals.
        clips={c['id']:c for c in self.queue.get_clips() if c['channel_id']==channel and c['status'] in ('uploaded','published')}
        with self.queue.connect() as c:
            done={r[0] for r in c.execute('SELECT queue_id FROM media_cleanup WHERE video_removed=1 AND archive_removed=1')}
        ig_cfg = self.config.get('instagram', {})
        ig_active = isinstance(ig_cfg, dict) and ig_cfg.get('enabled') is True and ig_cfg.get('auto_upload') is True
        ig_ledger = None
        if ig_active:
            from pipeline.instagram_publisher import InstagramLedger
            ig_ledger = InstagramLedger(self.queue.database_path)
        out=[]
        for row in self.recovery.get_states('completed'):
            clip=clips.get(row['queue_id'])
            if not clip or row.get('visibility_hold') or row['queue_id'] in done or row.get('destination_channel_id')!=cid or not row.get('youtube_video_id') or row['youtube_video_id']!=clip.get('youtube_video_id') or row.get('video_hash')!=clip['video_hash']: continue
            if ig_ledger is not None and ig_ledger.has_active_or_pending_work(channel, queue_id=clip['id'], video_hash=clip['video_hash']):
                continue
            path=Path(clip['video_path']).absolute()
            if path.resolve()!=path or not path.is_relative_to(self.workspace): continue
            parts=path.relative_to(self.workspace).parts
            normal=len(parts)>=4 and re.fullmatch(r'job_\d+',parts[0]) and parts[1].startswith('attempt_') and parts[2]=='clips'
            replacement=len(parts)==4 and parts[0]=='regenerated' and re.fullmatch(r'q\d+-[a-f0-9]{10}',parts[1]) and parts[2]=='clips'
            if not (normal or replacement): continue
            out.append((clip,row))
        return out

    def prune_completed_workspaces(self):
        if not settings(self.config)['cleanup']: return
        with self.queue.connect() as c:
            ids={r[0] for r in c.execute('SELECT queue_id FROM media_cleanup WHERE video_removed=1 AND archive_removed=1')}
        for clip in self.queue.get_clips():
            if clip['id'] in ids and clip['channel_id']==self.config.get('publishing',{}).get('channel_id','default'):
                self.cleanup_workspace(clip)

    def run(self, api):
        if not settings(self.config)['cleanup']: return 0
        from pipeline.duplicate_intelligence import DuplicateIndex
        index=DuplicateIndex(self.queue.database_path)
        pairs=self.candidates(); removed=0
        for i in range(0,len(pairs),50):
            batch=pairs[i:i+50]
            remote=api.videos().list(part='snippet,status',id=','.join(r['youtube_video_id'] for _,r in batch)).execute()
            items={v['id']:v for v in remote.get('items',[])}
            for clip,row in batch:
                if not confirmed_remote(items.get(row['youtube_video_id'],{}),row): continue
                if row.get('publish_at'):
                    with self.recovery.connect() as c:
                        c.execute('UPDATE upload_recovery SET schedule_confirmed=1 WHERE queue_id=?',(row['queue_id'],))
                # Verify that the handoff is complete: do not remove files that may be re-read on retry.
                if not self.completed_workspace(clip): continue
                original=Path(clip['video_path']).absolute(); archived=Path(row.get('stored_path') or '').absolute()
                expected=self.archive/(clip['video_hash']+original.suffix.lower())
                if archived!=expected or archived.resolve()!=archived: continue
                # Persist fingerprint BEFORE any unlink; archived copy can seed a legacy record.
                candidate=original if scoped_file(original,self.workspace) else archived
                if candidate.is_file():
                    if not scoped_file(candidate,self.workspace if candidate==original else self.archive): continue
                    try:
                        if not index.has_fingerprint(clip):
                            index.inspect(dict(clip,video_path=str(candidate)))
                    except (OSError,ValueError,RuntimeError,KeyError):
                        # Independent clips must not be blocked by a bad legacy fingerprint.
                        continue
                elif not index.has_fingerprint(clip): continue
                if not index.has_fingerprint(clip): continue
                all_clips=self.queue.get_clips(); states=self.recovery.get_states()
                # Shared hash / path may be required by any pending, failed or manual entry.
                def safe_other(c):
                    return c['id']==clip['id']  # shared media is retained, even across channels
                refs=[c for c in all_clips if c['video_hash']==clip['video_hash'] or Path(c['video_path']).absolute()==original]
                if not all(safe_other(c) for c in refs): continue
                if any(r['queue_id']!=row['queue_id'] and r.get('stored_path') and Path(r['stored_path']).absolute()==archived and r['state']!='completed' for r in states): continue
                with self.queue.connect() as c:
                    c.execute('INSERT OR IGNORE INTO media_cleanup(queue_id,verified_at) VALUES (?,?)',(clip['id'],datetime.now(timezone.utc).isoformat()))
                flags=[]
                for path,root in ((original,self.workspace),(archived,self.archive)):
                    if path.exists():
                        if not scoped_file(path,root) or self.queue.calculate_hash(path)!=clip['video_hash']: flags.append(0); continue
                        try: path.unlink(); removed+=1
                        except OSError: flags.append(0); continue
                    flags.append(int(not path.exists()))
                with self.queue.connect() as c:
                    c.execute('UPDATE media_cleanup SET video_removed=?,archive_removed=? WHERE queue_id=?',(*flags,clip['id']))
                if all(flags): self.cleanup_workspace(clip)
        self.prune_completed_workspaces()
        return removed

    def completed_workspace(self,clip):
        from pipeline.processing_queue import ProcessingQueue
        p=Path(clip['video_path']).absolute()
        if not p.is_relative_to(self.workspace): return None
        parts=p.relative_to(self.workspace).parts
        q=ProcessingQueue(self.config.get('processing',{}).get('database_path','database/processing_queue.db'))
        replacement=len(parts)==4 and parts[0]=='regenerated' and re.fullmatch(r'q\d+-[a-f0-9]{10}',parts[1]) and parts[2]=='clips'
        if replacement:
            old=self.queue.get_clip(int(parts[1].split('-')[0][1:]))
            if not old: return None
            op=Path(old['video_path']).absolute()
            if not op.is_relative_to(self.workspace): return None
            orig=op.relative_to(self.workspace).parts
            if len(orig)<4 or not re.fullmatch(r'job_\d+',orig[0]) or not orig[1].startswith('attempt_') or orig[2]!='clips': return None
            job=q.get_job(int(orig[0][4:]))
            work=self.workspace/orig[0]/orig[1]
        else:
            if len(parts)<4 or not re.fullmatch(r'job_\d+',parts[0]) or not parts[1].startswith('attempt_') or parts[2]!='clips': return None
            job=q.get_job(int(parts[0][4:]))
            work=self.workspace/parts[0]/parts[1]
        if not job or job['status']!='completed': return None
        result=job.get('result') or {}
        if Path(result.get('workspace','')).absolute()!=work: return None
        with q._connect() as c:
            try: handoff=c.execute('SELECT status FROM publishing_handoffs WHERE job_id=?',(job['id'],)).fetchone()
            except Exception: return None
        if not handoff or handoff[0]!='completed': return None
        report=result.get('report') or {}
        if replacement:
            from pipeline.replacement_provenance import resolve_replacement
            # This verifies the old/new hashes and the exact report, not the title.
            if not resolve_replacement(self.config,clip,job,report):
                # A cleanup journal entry is written only after remote identity,
                # replacement provenance and fingerprint checks. If a crash
                # followed the first unlink, allow the same exact row to finish.
                if p.exists(): return None
                with self.queue.connect() as c:
                    recorded=c.execute('SELECT 1 FROM media_cleanup WHERE queue_id=?',(clip['id'],)).fetchone()
                if not recorded: return None
                from pipeline.duplicate_intelligence import DuplicateIndex
                if not DuplicateIndex(self.queue.database_path).has_fingerprint(clip): return None
        elif not any(Path(x.get('video','')).absolute()==p for x in report.get('clips',[])): return None
        return work,report

    def cleanup_workspace(self,clip):
        from pipeline.application_lock import ApplicationLock
        lock=ApplicationLock(Path(__file__).resolve().parents[1]/'data'/'shared_processing.lock')
        if not lock.acquire(): return
        try:
            return self._cleanup_workspace_locked(clip)
        finally:
            lock.release()

    def _cleanup_workspace_locked(self,clip):
        completed=self.completed_workspace(clip)
        if not completed: return
        work,report=completed
        # Require each rendered clip to have its own verified-cleaned queue record. Duplicate-skipped
        # / rejected / pending clips conservatively retain the source. No rmtree of a workspace.
        with self.queue.connect() as c:
            clean={r[0] for r in c.execute('SELECT q.video_path FROM publishing_queue q JOIN media_cleanup m ON m.queue_id=q.id WHERE m.video_removed=1 AND m.archive_removed=1')}
        expected={Path(x['video']).absolute() for x in report.get('clips',[])}
        if not expected or not expected.issubset({Path(x).absolute() for x in clean}): return
        if any((Path(c['video_path']).absolute().is_relative_to(work) or c.get('source_url')==clip.get('source_url')) and c['status'] not in ('uploaded','published') for c in self.queue.get_clips()): return
        # Retain explicit queue/recovery references even if placed in raw/audio.
        protected={Path(c['video_path']).absolute() for c in self.queue.get_clips()}
        protected.update(Path(r['stored_path']).absolute() for r in self.recovery.get_states() if r.get('stored_path'))
        from pipeline.media_retention import _remove_media
        count, freed=_remove_media(work,('raw','audio'),protected,cleaner=self)
        if count:
            import logging
            logging.getLogger(__name__).info('Settled source cleanup: %s files; reclaimed at least %.2f MiB',count,freed/1024**2)
