"""No credentials/network: real SQLite, FFmpeg media and fake YouTube read API."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import shutil
import subprocess

from pipeline.lifecycle import (Cleanup, admission, choose_slot, confirmed_remote, confirm_schedules, schedule_enabled, utc, IST)
from pipeline.publishing_queue import PublishingQueue
from pipeline.publishing_storage import PublishingStorage
from pipeline.processing_queue import ProcessingQueue
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.duplicate_intelligence import DuplicateIndex

CID='UC'+'a'*22

def rejects(f):
    try: f()
    except (ValueError, RuntimeError): return
    raise AssertionError('Expected refusal')

class API:
    def __init__(self,items): self.items=items
    def videos(self): return self
    def list(self,**kwargs):
        assert kwargs['part']=='snippet,status'
        requested=kwargs['id'].split(',')
        return type('Request',(),{'execute':lambda self_: {'items':[x for x in self.items if x['id'] in requested]}})()

def main():
    with TemporaryDirectory() as tmp:
        root=Path(tmp).resolve(); work=root/'work'; archive=root/'archive'
        config={'processing':{'database_path':str(root/'processing.db'),'workspace_directory':str(work)},
                'publishing':{'database_path':str(root/'queue.db'),'storage_directory':str(archive),'enabled':True,'auto_upload':True,'privacy_status':'public'},
                'youtube':{'expected_channel_id':CID,'privacy_status':'public'}, 'duplicates':{'enabled':True},
                'automation_policy':{'enabled':True,'mode':'automatic_public','public_channel_consent':CID},
                'lifecycle':{'schedule':True,'schedule_channel':CID,'cleanup':True,'protect':True}}
        assert schedule_enabled(config)
        rejects(lambda:schedule_enabled(dict(config,lifecycle=dict(config['lifecycle'],schedule_channel='wrong'))))
        q=PublishingQueue(config['publishing']['database_path']); r=UploadRecoveryManager(q.database_path); p=ProcessingQueue(config['processing']['database_path']); store=PublishingStorage(archive)
        now=datetime.now(timezone.utc); future=now+timedelta(days=1)
        sample=root/'sample.mp4'
        subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=size=160x90:rate=12','-f','lavfi','-i','sine=frequency=440:sample_rate=16000','-t','6','-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',str(sample)],check=True,timeout=45)
        def add(n,manual=False):
            vid=str(n)*11; url='https://www.youtube.com/watch?v='+vid
            if manual:
                dst=root/'manual'/f'{n}.mp4'; dst.parent.mkdir(exist_ok=True)
            else:
                jid=p.add_job('source',vid,url,reuse_authorized=True)
                job=p.claim_next_job('fixture',require_metadata_verified=False)
                assert job['id']==jid
                workspace=work/f'job_{jid}'/f'attempt_{job["claim_token"]}'
                dst=workspace/'clips'/f'{n}.mp4'; dst.parent.mkdir(parents=True)
                for d in ('raw','audio'):
                    (workspace/d).mkdir(); (workspace/d/('source.mp4' if d=='raw' else 'source.wav')).write_bytes(b'temporary media')
                assert p.mark_completed(jid,'fixture',job['claim_token'],dict(workspace=str(workspace),report={'clips':[{'video':str(dst)}]}))
                with p._connect() as c:
                    c.execute('CREATE TABLE IF NOT EXISTS publishing_handoffs (job_id INTEGER PRIMARY KEY,status TEXT)')
                    c.execute("INSERT INTO publishing_handoffs VALUES (?,'completed')",(jid,))
            shutil.copyfile(sample,dst)
            # Distinct file hash, same decoded content for duplicate detection.
            with dst.open('ab') as f: f.write(bytes([n]))
            assert q.add_clip(dict(video_path=str(dst),clip_id=str(n),title='Fixture',source_url=url,duration=30),auto_approve=True)
            return q.get_clips()[-1],dst
        a,path=add(1); saved=store.store_video(path,a['video_hash'])
        slot=choose_slot(config,r,CID,now); assert slot and utc(slot)>now
        assert utc(slot).astimezone(IST).strftime('%H:%M') in ('10:00','14:00','18:00')
        args=dict(queue_id=a['id'],stored_path=saved,video_hash=a['video_hash'],total_bytes=saved.stat().st_size,destination_channel_id=CID)
        state=r.begin_attempt(**args,privacy_status='private',publish_at=slot)
        assert state['publish_at']==slot and choose_slot(config,r,CID,now)!=slot
        assert r.mark_completed(a['id'],'AAAAAAAAAAA')
        a=q.get_clip(a['id'])
        b,pending=add(2)
        reject_args=dict(queue_id=b['id'],stored_path=pending,video_hash=b['video_hash'],total_bytes=pending.stat().st_size,destination_channel_id=CID)
        rejects(lambda:r.begin_attempt(**reject_args,privacy_status='private',publish_at=slot))
        rejects(lambda:r.begin_attempt(**reject_args,privacy_status='public',publish_at=slot))
        bslot=choose_slot(config,r,CID,now)
        r.begin_attempt(**reject_args,privacy_status='private',publish_at=bslot)
        r.record_failure(b['id'],'fixture',retryable=True,definitely_not_started=True)
        with r.connect() as c: c.execute('UPDATE upload_recovery SET next_retry_at=NULL WHERE queue_id=?',(b['id'],))
        rejects(lambda:r.begin_attempt(**reject_args,privacy_status='private'))
        rejects(lambda:r.begin_attempt(**reject_args,privacy_status='private',publish_at=(future+timedelta(days=1)).isoformat()))
        assert r.begin_attempt(**reject_args,privacy_status='private',publish_at=bslot)['publish_at']==bslot
        # Manually generated uploaded clip must remain protected.
        m,manual=add(3,True); msave=store.store_video(manual,m['video_hash']); r.begin_attempt(m['id'],msave,m['video_hash'],msave.stat().st_size,CID); r.mark_completed(m['id'],'CCCCCCCCCCC')
        state=r.get_state(a['id']); item=dict(id='AAAAAAAAAAA',snippet={'channelId':CID},status={'uploadStatus':'uploaded','privacyStatus':'private','publishAt':slot})
        cleaner=Cleanup(config,q,r); assert cleaner.run(API([item]))==0 and path.exists() and saved.exists()
        assert confirm_schedules(API([item]),r,CID)
        item['status']['uploadStatus']='processed'; item['status']['publishAt']=(future+timedelta(days=2)).isoformat()
        assert cleaner.run(API([item]))==0 and path.exists()
        item['status']['publishAt']=slot; item['snippet']['channelId']='wrong'
        assert cleaner.run(API([item]))==0 and path.exists()
        item['snippet']['channelId']=CID
        assert confirmed_remote(item,state,now)
        assert cleaner.run(API([item]))==2
        assert not path.exists() and not saved.exists() and pending.exists() and manual.exists() and msave.exists()
        workspace=path.parent.parent
        assert not list((workspace/'raw').iterdir()) and not list((workspace/'audio').iterdir())
        index=DuplicateIndex(q.database_path); assert index.has_fingerprint(a)
        assert index.inspect(a,historical=True)=={'matches':[],'reviewed':False}
        assert index.inspect(b)['matches'][0]['queue_id']==a['id']
        assert cleaner.run(API([item]))==0
        with patch('pipeline.lifecycle.storage_stats',return_value={'free_bytes':19*1024**3,'media_bytes':0}): assert not admission(config)[0]
        with patch('pipeline.lifecycle.storage_stats',return_value={'free_bytes':100*1024**3,'media_bytes':30*1024**3}): assert not admission(config)[0]
        print('PASS: persistent slot reservation and retry binding; remote verification, protected manual/pending media, real fingerprint retention, source cleanup, storage gates')
    # Actual uploader body with no network. In the project environment Google deps are required.
    try:
        from pipeline.youtube_uploader import YouTubeUploader
    except ModuleNotFoundError as exc:
        print('SKIP uploader body check in this environment:',exc.name)
    else:
        slot=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
        body=YouTubeUploader({'made_for_kids':False,'_authorized_schedule':True,'_authorized_upload_privacy':'private'}).prepare_metadata({'title':'Fixture','_publish_at':slot})
        assert body['status']['privacyStatus']=='private' and utc(body['status']['publishAt'])==utc(slot)
        rejects(lambda:YouTubeUploader({'made_for_kids':False}).prepare_metadata({'title':'Fixture','_publish_at':slot}))
        print('PASS: actual YouTube metadata uses private + publishAt only with explicit scheduling authorization')
    print('ALL LIFECYCLE OFFLINE CHECKS PASSED')

if __name__=='__main__': main()
