"""Quarantine a legacy interrupted upload; optionally inspect a user-supplied remote ID.
Never inserts, deletes, reschedules, or publishes a YouTube video.
"""
import argparse
import json
import re
import sys
from contextlib import ExitStack
from pathlib import Path
import yaml
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from pipeline.application_lock import ApplicationLock
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',default='config.yaml');p.add_argument('--queue-id',type=int,required=True);p.add_argument('--hold',action='store_true');p.add_argument('--video-id');p.add_argument('--confirm-existing',action='store_true');a=p.parse_args()
    c=yaml.safe_load(Path(a.config).read_text(encoding='utf-8-sig'));pub=c['publishing'];q=PublishingQueue(pub['database_path']);r=UploadRecoveryManager(q.database_path)
    with ExitStack() as stack:
        for lock in (c['orchestrator']['instance_lock'],pub['worker_lock']): stack.enter_context(ApplicationLock(lock))
        clip=q.get_clip(a.queue_id); state=r.get_state(a.queue_id)
        if not clip or not state or clip['channel_id']!=pub.get('channel_id','default'): raise ValueError('Queue/recovery identity mismatch')
        if a.hold and state['state'] in ('uploading','retry_wait'): r.require_reconciliation(a.queue_id,'Legacy edit interrupted; verify remote video manually before reconciliation.')
        state=r.get_state(a.queue_id)
        print(json.dumps({'queue_id':a.queue_id,'title':clip['title'],'state':state['state'],'publish_at':state.get('publish_at'),'video_id':state.get('youtube_video_id')},indent=2))
        if a.confirm_existing and not a.video_id: raise ValueError('Remote video ID required')
        if a.video_id:
            if not re.fullmatch(r'[A-Za-z0-9_-]{11}',a.video_id): raise ValueError('Invalid video ID')
            from pipeline.youtube_uploader import YouTubeUploader
            from pipeline.lifecycle import confirmed_remote
            uploader=YouTubeUploader(c['youtube']);uploader.connect();api=uploader.youtube
            try:
                items=api.videos().list(part='snippet,status',id=a.video_id).execute().get('items',[])
                if len(items)!=1 or items[0]['snippet']['channelId']!=c['youtube']['expected_channel_id']: raise ValueError('Video not found on authenticated channel')
                remote=items[0]; print(json.dumps({'id':remote['id'],'title':remote['snippet']['title'],'status':remote['status'].get('privacyStatus'),'publish_at':remote['status'].get('publishAt')},indent=2))
                if a.confirm_existing:
                    if state['state']!='reconciliation_required' or remote['snippet']['title']!=clip['title']: raise ValueError('Hold the queue first; remote title must match exactly')
                    # Manual confirmation is essential; API title/channel are not a content hash.
                    r.reconcile_confirmed_upload(a.queue_id,a.video_id,confirmed=True)
                    if state.get('publish_at') and confirmed_remote(remote,dict(state,youtube_video_id=a.video_id),processed=False):
                        with r.connect() as db: db.execute('UPDATE upload_recovery SET schedule_confirmed=1 WHERE queue_id=?',(a.queue_id,))
                    print('Existing upload recorded. No new upload or remote change.')
            finally:
                if hasattr(api,'close'): api.close()
        elif state['state']=='reconciliation_required': print('Held; do not retry. Inspect YouTube Studio manually.')

if __name__=='__main__': main()
