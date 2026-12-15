"""Stopped-installation maintenance. No YouTube inserts, deletes or reschedules.
Optional remote reads identify possible matches; only explicit human confirmation
can associate an unverified legacy upload with a remote video.
"""
import argparse
from collections import Counter
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline import channel_lifecycle as cl
from pipeline.application_lock import ApplicationLock
from pipeline.workspace_auth import no_links, inside, validate_config_paths
from pipeline.privacy_consent import allowed
from pipeline.local_source_policy import local_only
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.backlog_quality import promote_pending

VIDEO=re.compile(r'[A-Za-z0-9_-]{11}\Z')

def eligible_match(clip, state, item, expected, used):
    vid=item.get('id',''); snippet=item.get('snippet',{}); status=item.get('status',{})
    return bool(VIDEO.fullmatch(vid) and vid not in used and expected and
        state.get('state')=='reconciliation_required' and clip.get('status')=='uploading' and
        state.get('video_hash')==clip.get('video_hash') and
        (not state.get('destination_channel_id') or state['destination_channel_id']==expected) and
        (not state.get('youtube_video_id') or state['youtube_video_id']==vid) and
        (not clip.get('youtube_video_id') or clip['youtube_video_id']==vid) and
        snippet.get('channelId')==expected and snippet.get('title')==clip.get('title') and
        status.get('uploadStatus') in ('uploaded','processed') and
        status.get('privacyStatus') in ('private','public','unlisted'))


def remote_candidates(api, expected, states):
    """Bounded, read-only scan. A missing match proves nothing."""
    ids={s['youtube_video_id'] for s in states if VIDEO.fullmatch(s.get('youtube_video_id') or '')}
    channels=api.channels().list(part='contentDetails',mine=True).execute().get('items',[])
    channel=next((x for x in channels if x.get('id')==expected),None)
    if channel is None: raise ValueError('Authenticated destination mismatch')
    playlist=channel['contentDetails']['relatedPlaylists']['uploads']
    page=None
    for _ in range(4):
        args=dict(part='contentDetails',playlistId=playlist,maxResults=50)
        if page: args['pageToken']=page
        result=api.playlistItems().list(**args).execute()
        for item in result.get('items',[]):
            vid=item.get('contentDetails',{}).get('videoId','')
            if VIDEO.fullmatch(vid): ids.add(vid)
        page=result.get('nextPageToken')
        if not page:break
    ids=sorted(ids); items=[]
    for i in range(0,len(ids),50):
        items.extend(api.videos().list(part='snippet,status',id=','.join(ids[i:i+50])).execute().get('items',[]))
    return items


def remote_review(cfg, queue, recovery, confirm=False):
    from pipeline.youtube_uploader import YouTubeUploader
    from pipeline.lifecycle import inspect_future_schedules, confirmed_remote
    expected=cfg.get('youtube',{}).get('expected_channel_id')
    if not expected: return {'status':'destination_not_configured'}
    uploader=YouTubeUploader(cfg['youtube'])
    try:
        # Do not emit account name in the shareable report.
        with redirect_stdout(io.StringIO()): uploader.connect()
        api=uploader.youtube
        if uploader.channel.get('channel_id')!=expected: raise ValueError('Authenticated destination mismatch')
        schedules=inspect_future_schedules(api,recovery,expected)
        states=recovery.get_states('reconciliation_required')
        result={'status':'read_only_check_complete','future_slots_matched':len(schedules['matched']),
                'future_slots_mismatched':len(schedules['mismatched']),'future_slots_checked':len(schedules['matched'])+len(schedules['mismatched']),'unresolved':len(states),'candidate_matches':0,'confirmed':0}
        if not states:return result
        items=remote_candidates(api,expected,states)
        used={x['youtube_video_id'] for x in queue.get_clips() if x.get('youtube_video_id')}
        for state in states:
            clip=queue.get_clip(state['queue_id'])
            if not clip:continue
            matches=[x for x in items if eligible_match(clip,state,x,expected,used)]
            result['candidate_matches']+=len(matches)
            if not confirm:continue
            print('Unresolved queue',clip['id'],file=sys.stderr)
            print('Local title:',clip.get('title'),file=sys.stderr)
            print('Local clip:',clip.get('video_path'),file=sys.stderr)
            if not matches:print('No match in bounded recent scan; you may inspect older videos in YouTube Studio.',file=sys.stderr)
            for item in matches:print('  https://www.youtube.com/watch?v='+item['id'],file=sys.stderr)
            print('Verify the actual video in YouTube Studio. A title match alone is NOT proof.',file=sys.stderr)
            try: answer=input('Enter exact video ID ONLY if verified, or Enter to leave held: ').strip()
            except (EOFError,KeyboardInterrupt):answer=''
            if not VIDEO.fullmatch(answer):continue
            # Re-fetch immediately, verify identity and state again before local completion.
            live=api.videos().list(part='snippet,status',id=answer).execute().get('items',[])
            current=recovery.get_state(clip['id']); fresh=queue.get_clip(clip['id'])
            if len(live)!=1 or not current or not fresh or not eligible_match(fresh,current,live[0],expected,used):continue
            status=live[0]['status']; row=dict(current,youtube_video_id=answer,destination_channel_id=expected)
            if not confirmed_remote(live[0],row,processed=False):
                print('Remote visibility/schedule mismatch; leaving held.',file=sys.stderr);continue
            # Require strict visibility for unscheduled records; never silently accept a public surprise.
            if not row.get('publish_at') and status.get('privacyStatus')!=row.get('privacy_status','private'):continue
            if recovery.mark_completed(clip['id'],answer,observed_privacy=status['privacyStatus']):
                with recovery.connect() as db:
                    db.execute('UPDATE upload_recovery SET destination_channel_id=?, schedule_confirmed=CASE WHEN publish_at IS NOT NULL THEN 1 ELSE schedule_confirmed END WHERE queue_id=? AND state=? AND youtube_video_id=?',(expected,clip['id'],'completed',answer))
                result['confirmed']+=1;used.add(answer)
        return result
    finally:
        if uploader.youtube is not None and hasattr(uploader.youtube,'close'):uploader.youtube.close()


def maintenance(root,remote=False,confirm=False):
    root=no_links(root)
    if Path.cwd().resolve()!=root: raise ValueError('Run from the selected project root')
    report={'profiles':[],'errors':[],'remote_mutations':False}
    with ExitStack() as stack:
        stack.enter_context(ApplicationLock(root/'data/master.lock'))
        stack.enter_context(ApplicationLock(root/'data/profile_creation.lock'))
        configs=cl.configurations(root); cfgs={n:cl.read_config(p) for n,p in configs.items()}
        # Preflight all paths and unique DB ownership before any change.
        claimed=set();destinations=set();locks={root/'data/shared_processing.lock',root/'data/creator_jobs/creator.lock'}
        for name,cfg in cfgs.items():
            validate_config_paths(root,cfg)
            if cfg.get('publishing',{}).get('channel_id','default')!=name:raise ValueError('Profile identity mismatch')
            destination=cfg.get('youtube',{}).get('expected_channel_id')
            if destination:
                if destination in destinations:raise ValueError('Duplicate destination refused')
                destinations.add(destination)
            for group,default in [('processing','database/processing_queue.db'),('publishing','database/publishing_queue.db'),('source_monitor','database/source_registry.db')]:
                path=inside(root,cfg.get(group,{}).get('database_path',default)); key=os.path.normcase(str(path))
                if key in claimed:raise ValueError('Shared runtime database refused')
                claimed.add(key)
                for suffix in ('-wal','-shm','-journal'):inside(root,str(path)+suffix)
            locks.update(cl.lock_paths(root,cfg))
        locks.discard(root/'data/master.lock');locks.discard(root/'data/profile_creation.lock')
        for lock in sorted(locks,key=str):stack.enter_context(ApplicationLock(inside(root,lock)))
        if configs!=cl.configurations(root) or any(cl.read_config(p)!=cfgs[n] for n,p in configs.items()):raise ValueError('Profile configuration changed; retry while stopped')
        for name,path in configs.items():
            cfg=cfgs[name]; out={'profile':name,'recovered_jobs':0,'approved_after_review':0};report['profiles'].append(out)
            if path.name!='config.yaml':out['status']='inactive_profile_unchanged';continue
            try:
                out['recovered_jobs']=len(cl.recover_abandoned(root,cfg))
                proc=inside(root,cfg.get('processing',{}).get('database_path','database/processing_queue.db'))
                out['running_records_remaining']=sum(s=='running' for s, in cl.rows(proc,'processing_jobs',['status']))
                pub=inside(root,cfg.get('publishing',{}).get('database_path','database/publishing_queue.db'))
                if not pub.is_file():out['status']='no_publishing_database';continue
                queue=PublishingQueue(pub); opts=cfg.get('publishing',{})
                recovery=UploadRecoveryManager(pub,max_attempts=int(opts.get('max_upload_attempts',5)),initial_delay=int(opts.get('retry_delay_seconds',60)),max_delay=int(opts.get('max_retry_delay_seconds',1800)))
                if any(c['channel_id']!=name for c in queue.get_clips()):raise ValueError('Foreign queue records refused')
                out['orphaned_uploads_quarantined']=len(recovery.recover_orphaned_uploads(confirmed_worker_stopped=True))
                # A resumable session retains the normal worker retry policy. No reset or fresh upload.
                out['interrupted_uploads_recovered']=len(recovery.recover_interrupted(confirmed_worker_stopped=True))
                outcomes={}
                if allowed(cfg) and not local_only(cfg) and opts.get('enabled') is True:
                    out['approved_after_review']=promote_pending(cfg,queue,recovery,max_probes=40,outcomes=outcomes)
                pending=queue.get_clips('pending_review')
                out['review_outcomes']=dict(Counter(outcomes.values()))
                out['pending_review_remaining']=len(pending)
                out['pending_review_reasons']=dict(Counter(outcomes.get(c['id'],'not_automatically_reviewed') for c in pending))
                if remote and allowed(cfg):
                    try:out['remote']=remote_review(cfg,queue,recovery,confirm)
                    except Exception as exc:out['remote']={'status':'not_verified','error_type':type(exc).__name__}
                else:out['remote']={'status':'not_requested_or_consent_missing'}
                out['reconciliation_remaining']=len(recovery.get_states('reconciliation_required'))
                out['status']='maintenance_complete'
            except Exception as exc:
                out['status']='maintenance_incomplete';out['error_type']=type(exc).__name__;report['errors'].append(name)
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True);p.add_argument('--remote-check',action='store_true');p.add_argument('--confirm-matches',action='store_true');a=p.parse_args()
    if a.confirm_matches and not a.remote_check:p.error('--confirm-matches requires --remote-check')
    out=no_links(a.output)
    if out.exists() or out.is_relative_to(ROOT) or not out.parent.is_dir():p.error('Choose a new report file outside the project')
    try: result=maintenance(ROOT,a.remote_check,a.confirm_matches)
    except (ValueError,OSError,RuntimeError) as exc:print('Maintenance refused:',type(exc).__name__,file=sys.stderr);return 1
    with out.open('x',encoding='utf-8') as f:json.dump(result,f,indent=2)
    print(json.dumps(result,indent=2));return int(bool(result['errors']))

if __name__=='__main__':raise SystemExit(main())
