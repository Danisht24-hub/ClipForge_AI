"""Offline integration tests for storage pressure, retention and UTF-8 recovery."""
import hashlib
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import yaml
from pipeline.lifecycle import Cleanup, media_usage, confirm_schedules, admission
from pipeline.media_retention import prune_terminal_attempts, prune_before_processing
from pipeline.processing_queue import ProcessingQueue
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.encoding_recovery import retry_encoding_failures


def main():
    with TemporaryDirectory() as tmp:
        root=Path(tmp).resolve(); work=root/'work'; work.mkdir(); archive=root/'archive'; archive.mkdir()
        sources=root/'sources.yaml'; sources.write_text(yaml.safe_dump({'version':1,'sources':[{'id':'s','name':'Authorized fixture','channel_id':'UC'+'a'*22,'enabled':True,'reuse_authorized':True}]}),encoding='utf-8')
        config={'processing':{'database_path':str(root/'proc.db'),'workspace_directory':str(work)},'publishing':{'database_path':str(root/'pub.db'),'storage_directory':str(archive)},'source_monitor':{'sources_file':str(sources)},'lifecycle':{'cleanup':True,'protect':True},'youtube':{'expected_channel_id':'UC'+'b'*22}}
        p=ProcessingQueue(config['processing']['database_path']);q=PublishingQueue(config['publishing']['database_path']);r=UploadRecoveryManager(q.database_path);cleaner=Cleanup(config,q,r)
        with p._connect() as c:c.execute('CREATE TABLE publishing_handoffs(job_id INTEGER PRIMARY KEY,status TEXT)')
        def claim(n):
            url='https://www.youtube.com/watch?v='+str(n)*11
            jid=p.add_job('s',str(n)*11,url,reuse_authorized=True);j=p.claim_next_job('worker',require_metadata_verified=False);assert j['id']==jid
            attempt=work/f'job_{jid}'/('attempt_'+j['claim_token']);(attempt/'raw').mkdir(parents=True);(attempt/'audio').mkdir();(attempt/'clips').mkdir();(attempt/'transcripts').mkdir()
            raw=attempt/'raw'/'input.mp4';raw.write_bytes(b'original media'+bytes([n])); (attempt/'audio'/'input.wav').write_bytes(b'audio'); (attempt/'transcripts'/'input.json').write_text('{}')
            return jid,j,attempt,raw,url
        def complete(jid,j,attempt,clip_paths):
            assert p.mark_completed(jid,'worker',j['claim_token'],dict(workspace=str(attempt),report={'clips':[{'video':str(x)} for x in clip_paths]}))
            with p._connect() as c:c.execute("INSERT INTO publishing_handoffs VALUES (?,'completed')",(jid,))
        def row(path,url,n):
            path.write_bytes(b'clip'+bytes([n]));assert q.add_clip(dict(video_path=str(path),clip_id=str(n),title='Fixture',source_url=url,duration=30),auto_approve=False);return q.get_clips()[-1]
        # Completed source with rejected output is reclaimable; pending source is not.
        jid,j,a,raw,url=claim(1); rejected=a/'clips'/'reject.mp4';c=row(rejected,url,1);assert q.reject_clip(c['id']);complete(jid,j,a,[rejected]);raw_hash=hashlib.sha256(raw.read_bytes()).hexdigest()
        jid2,j2,b,raw2,url2=claim(2); pending=b/'clips'/'pending.mp4';row(pending,url2,2);complete(jid2,j2,b,[pending]);
        # Failed attempt with no references, checkpoint/metadata remain.
        jid3,j3,d,raw3,url3=claim(3);p.mark_failed(jid3,'worker',j3['claim_token'],'fixture failure',retryable=False);(d/'source_checkpoint.json').write_text('{}');
        jid4,j4,e,raw4,url4=claim(4);p.mark_failed(jid4,'worker',j4['claim_token'],'fixture retry',retryable=True);(e/'source_checkpoint.json').write_text('{}')
        jid5,j5,f,raw5,url5=claim(5);p.mark_failed(jid5,'worker',j5['claim_token'],'fixture retry',retryable=True)
        jid6,j6,g,raw6,url6=claim(6); # running must survive
        outside=root/'manual.mp4';outside.write_bytes(b'manual')
        try: (d/'raw'/'link.mp4').symlink_to(outside)
        except OSError: print('SKIP symlink fixture (Windows permission / filesystem)')
        old=time.time()-7200
        for x in (raw3,raw4,raw5,raw6):os.utime(x,(old,old))
        # The maintenance worker cannot get the shared resource while a
        # processing worker owns it. The new boundary hook can clean safely
        # without releasing that lock, but must not bypass the publishing lock.
        from pipeline.application_lock import ApplicationLock
        shared_path=Path(__file__).resolve().parents[1]/'data'/'shared_processing.lock'
        config['publishing']['worker_lock']=str(root/'pub.lock')
        live=root/'config.yaml'; live.write_text(yaml.safe_dump(config), encoding='utf-8')
        with ApplicationLock(shared_path) as shared:
            assert prune_terminal_attempts(cleaner,grace_seconds=0)==(0,0)
            assert raw3.exists()
            with ApplicationLock(root/'pub.lock'):
                assert prune_before_processing(config,live,shared,grace_seconds=0) is None
                assert raw3.exists()
            live.write_text(yaml.safe_dump(dict(config,lifecycle={'cleanup':False})),encoding='utf-8')
            assert prune_before_processing(config,live,shared,grace_seconds=0) is None
            assert raw3.exists()
            live.write_text(yaml.safe_dump(config),encoding='utf-8')
            count,freed=prune_before_processing(config,live,shared,grace_seconds=0)
            assert shared.handle is not None
            assert not ApplicationLock(shared_path).acquire()
        assert count>=4 and freed>0
        assert not raw.exists() and rejected.exists() and (a/'transcripts'/'input.json').exists()
        assert raw2.exists() and pending.exists() and not raw3.exists() and (d/'source_checkpoint.json').exists()
        assert raw4.exists() and not raw5.exists() and raw6.exists() and outside.exists()
        with q.connect() as con:assert con.execute('SELECT sha256 FROM retired_source_media WHERE path=?',(str(raw),)).fetchone()[0]==raw_hash
        assert prune_terminal_attempts(cleaner,grace_seconds=0)==(0,0)
        # Exercise the actual processing-worker hook, not only the helper.
        from pipeline.processing_worker import ProcessingWorker
        raw3.write_bytes(b'old failed media')
        os.utime(raw3,(old,old))
        worker=ProcessingWorker.__new__(ProcessingWorker)
        worker.config=config; worker.config_path=live
        worker.settings={'enabled':True,'auto_process':True};worker.stop_requested=False
        def before_claim():
            assert not raw3.exists() and raw6.exists() and raw2.exists()
            return None
        with patch.object(worker,'_run_once_with_resource',side_effect=before_claim) as claim_step:
            assert worker.run_once() is None
            claim_step.assert_called_once()
        # Hardlinks count once; no physical space inflation.
        x=root/'measure';x.mkdir();(x/'first.mp4').write_bytes(b'123456');
        try: os.link(x/'first.mp4',x/'second.mp4')
        except OSError: print('SKIP hardlink creation (filesystem)')
        assert media_usage([x,x])['media_bytes']==6
        with patch('pipeline.lifecycle.storage_stats',return_value={'free_bytes':100*1024**3,'media_bytes':0}),patch('pipeline.lifecycle.shared_storage_stats',return_value={'media_bytes':30*1024**3}):
            assert not admission(dict(config,editing_v12={'enabled':True}))[0]
        # Old encoding failure gets one retry, not auth failures or active jobs.
        p.mark_failed(jid6,'worker',j6['claim_token'],"'charmap' codec can't encode characters",retryable=False)
        assert retry_encoding_failures(config,p)==[jid6];assert p.get_job(jid6)['status']=='pending'
        with p._connect() as con:con.execute("UPDATE processing_jobs SET status='failed',error_message='UnicodeEncodeError' WHERE id=?",(jid6,))
        assert retry_encoding_failures(config,p)==[]
        # One bad remote reservation does not stop verification of a second.
        now=datetime.now(timezone.utc);slot=(now+timedelta(days=1)).isoformat()
        class Recovery:
            def __init__(self):self.rows=[dict(queue_id=100,youtube_video_id='a',destination_channel_id='chan',publish_at=slot),dict(queue_id=101,youtube_video_id='b',destination_channel_id='chan',publish_at=slot)]
            def get_states(self,state):return self.rows
            def connect(self):return r.connect()
        with r.connect() as con:
            for i in (100,101):con.execute("INSERT INTO upload_recovery(queue_id,state,created_at,updated_at) VALUES (?,'completed',?,?)",(i,now.isoformat(),now.isoformat()))
        class API:
            def videos(self):return self
            def list(self,**kwargs):return self
            def execute(self):return {'items':[dict(id='b',snippet={'channelId':'chan'},status={'uploadStatus':'uploaded','privacyStatus':'private','publishAt':slot})]}
        assert not confirm_schedules(API(),Recovery(),'chan')
        assert r.get_state(100)['schedule_confirmed']==0 and r.get_state(101)['schedule_confirmed']==1
    print('PASS: source hash retained; settled sources, failed/partial attempts reclaimed; review, active, manual, checkpoint and symlink targets protected; hardlinks counted once; single encoding retry; independent remote reservation checks')
if __name__=='__main__': main()
