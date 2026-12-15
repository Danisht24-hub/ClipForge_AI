"""Offline tests: timestamp safety, local maintenance, held uploads and candidate matching."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, Mock
import os
import unittest
import yaml
from pipeline.processing_queue import ProcessingQueue
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.application_lock import ApplicationLock
from pipeline.backlog_quality import promote_pending, _attempted
from tools.windows_maintenance import maintenance, eligible_match, remote_candidates

NOW=datetime(2026,12,15,10,0,tzinfo=timezone.utc)
ROOT=Path(__file__).resolve().parents[1]

class Repairs(unittest.TestCase):
    def jobs(self,q):
        for i in range(4):
            q.add_job('source',f'video{i}',f'https://example.invalid/{i}',reuse_authorized=True)
            self.assertIsNotNone(q.claim_next_job('fixture',max_concurrent_jobs=4,require_metadata_verified=False))
        with q._connect() as db:
            # Stale UTC instant expressed with a positive offset (lexically future).
            for i,t in enumerate([(NOW-timedelta(minutes=5)).astimezone(timezone(timedelta(hours=5,minutes=30))).isoformat(),
                (NOW-timedelta(seconds=5)).astimezone(timezone(timedelta(hours=-5))).isoformat(),
                '2026-12-01T00:00:00','invalid'],1):
                db.execute('UPDATE processing_jobs SET heartbeat_at=? WHERE id=?',(t,i))

    def test_timestamp_recovery(self):
        with TemporaryDirectory() as d:
            q=ProcessingQueue(Path(d)/'processing.db',clock=lambda:NOW); self.jobs(q)
            self.assertEqual(q.recover_stale_jobs(confirmed_worker_stopped=True),[{'job_id':1,'status':'retry_wait'}])
            self.assertEqual([q.get_job(i)['status'] for i in range(1,5)],['retry_wait','running','running','running'])
            self.assertEqual(q.recover_stale_jobs(confirmed_worker_stopped=True),[])

    def test_maintenance_real_databases(self):
        with TemporaryDirectory() as d:
            root=Path(d).resolve(); original=Path.cwd()
            try:
                os.chdir(root)
                cfg=yaml.safe_load((ROOT/'config.example.yaml').read_text()); cfg['publishing']['enabled']=True
                cfg['automation_policy']={'mode':'automatic_public'};cfg['editing_v12'].update(enabled=True,require_manual_review=False)
                cfg['duplicates']['enabled']=False
                (root/'config.yaml').write_text(yaml.safe_dump(cfg))
                now=datetime.now(timezone.utc);q=ProcessingQueue(root/'database/processing_queue.db')
                q.add_job('source','fixture','https://example.invalid/fixture',reuse_authorized=True)
                q.claim_next_job('fixture',require_metadata_verified=False)
                with q._connect() as db:db.execute('UPDATE processing_jobs SET heartbeat_at=?',((now-timedelta(minutes=10)).isoformat(),))
                pub=PublishingQueue(root/'database/publishing_queue.db'); clip=root/'fixture.mp4';clip.write_bytes(b'not a rendered clip')
                pub.add_clip(dict(clip_id='fixture',title='Fixture',video_path=str(clip),duration=30))
                with pub.connect() as db:db.execute("UPDATE publishing_queue SET status='uploading' WHERE id=1")
                # Active worker must prevent even a stale recovery.
                with ApplicationLock(root/'data/shared_processing.lock'):
                    with self.assertRaises(RuntimeError):maintenance(root)
                self.assertEqual(q.get_job(1)['status'],'running')
                report=maintenance(root)
                self.assertEqual(report['errors'],[]);self.assertEqual(report['profiles'][0]['recovered_jobs'],1)
                self.assertEqual(report['profiles'][0]['orphaned_uploads_quarantined'],1)
                self.assertEqual(q.get_job(1)['status'],'retry_wait')
                self.assertEqual(pub.get_clip(1)['status'],'uploading')
                rec=UploadRecoveryManager(pub.database_path)
                self.assertEqual(rec.get_state(1)['state'],'reconciliation_required')
                self.assertEqual(maintenance(root)['profiles'][0]['recovered_jobs'],0)
                self.assertEqual(rec.get_state(1)['state'],'reconciliation_required')
            finally:os.chdir(original)

    def test_review_batch_no_bypass(self):
        with TemporaryDirectory() as d:
            p=Path(d); q=PublishingQueue(p/'pub.db'); r=UploadRecoveryManager(q.database_path)
            cfg={'automation_policy':{'mode':'automatic_public'},'editing_v12':{'enabled':True},'publishing':{'channel_id':'default'},'duplicates':{'enabled':False}}
            for i in range(4):
                f=p/f'{i}.mp4';f.write_bytes(str(i).encode());q.add_clip(dict(clip_id=str(i),title='Fixture',video_path=str(f),duration=30))
                if i: f.with_suffix('.editing.json').write_text('{}')
            outcomes={};_attempted.clear()
            with patch('pipeline.backlog_quality.revalidate',side_effect=ValueError('Content remains uncertain; preview required.')):
                self.assertEqual(promote_pending(cfg,q,r,max_probes=40,outcomes=outcomes),0)
            self.assertEqual(outcomes,{1:'missing_editing_evidence',2:'uncertain_content',3:'uncertain_content',4:'uncertain_content'})
            self.assertEqual(len(q.get_clips('pending_review')),4);self.assertEqual(r.get_states(),[])

    def test_remote_candidate_identity(self):
        clip={'status':'uploading','video_hash':'hash','title':'Fixture','youtube_video_id':None}
        state={'state':'reconciliation_required','video_hash':'hash','destination_channel_id':'channel'}
        item={'id':'abcdefghijk','snippet':{'channelId':'channel','title':'Fixture'},'status':{'uploadStatus':'processed','privacyStatus':'private'}}
        self.assertTrue(eligible_match(clip,state,item,'channel',set()))
        self.assertFalse(eligible_match(clip,state,item,'channel',{'abcdefghijk'}))
        self.assertFalse(eligible_match(clip,dict(state,video_hash='different'),item,'channel',set()))
        self.assertFalse(eligible_match(clip,state,item,'wrong',set()))
        self.assertFalse(eligible_match(clip,dict(state,youtube_video_id='zzzzzzzzzzz'),item,'channel',set()))
        api=Mock();api.channels.return_value.list.return_value.execute.return_value={'items':[{'id':'channel','contentDetails':{'relatedPlaylists':{'uploads':'playlist'}}}]}
        api.playlistItems.return_value.list.return_value.execute.return_value={'items':[{'contentDetails':{'videoId':'abcdefghijk'}}]}
        api.videos.return_value.list.return_value.execute.return_value={'items':[item]}
        self.assertEqual(remote_candidates(api,'channel',[]),[item]);api.videos.return_value.insert.assert_not_called()
        with self.assertRaises(ValueError):remote_candidates(api,'wrong',[])

if __name__=='__main__':unittest.main(verbosity=2)
