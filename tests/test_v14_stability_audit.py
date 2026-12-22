"""Targeted regression for bugs found in reconstructed v1.3. Offline only."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from pipeline.application_lock import ApplicationLock
from pipeline.processing_queue import ProcessingQueue
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.lifecycle import Cleanup, verify_visibility_holds
from pipeline.media_retention import prune_terminal_attempts
from pipeline.continuous_flow import flow_warnings, stage_from_log
from types import SimpleNamespace

NOW=datetime(2026,12,5,9,tzinfo=timezone.utc)
CID='UC'+'c'*22

class API:
    def __init__(self,items): self.items=items
    def videos(self): return self
    def list(self,**kwargs): return self
    def execute(self): return {'items':self.items}


def main():
    with TemporaryDirectory() as td:
        root=Path(td).resolve(); work=root/'work'; archive=root/'archive'; work.mkdir(); archive.mkdir()
        proc=ProcessingQueue(root/'proc.db',clock=lambda:NOW)
        pub=PublishingQueue(root/'pub.db'); recovery=UploadRecoveryManager(pub.database_path,clock=lambda:NOW)
        config={'processing':{'database_path':str(proc.database_path),'workspace_directory':str(work)}, 'publishing':{'database_path':str(pub.database_path),'storage_directory':str(archive)},'youtube':{'expected_channel_id':CID}, 'lifecycle':{'cleanup':True,'protect':True}}
        cleaner=Cleanup(config,pub,recovery)
        jid=proc.add_job('authorized','abcdefghijk','https://www.youtube.com/watch?v=abcdefghijk',reuse_authorized=True,max_attempts=1)
        job=proc.claim_next_job('worker',require_metadata_verified=False)
        assert job['attempts']==1
        assert not proc.defer_for_storage(jid,'wrong-worker',job['claim_token'],'Storage protection: budget')
        assert proc.defer_for_storage(jid,'worker',job['claim_token'],'Storage protection: budget')
        assert proc.get_job(jid)['status']=='retry_wait' and proc.get_job(jid)['attempts']==0
        assert proc.claim_next_job('worker',require_metadata_verified=False) is None
        proc.clock=lambda:NOW+timedelta(minutes=21)
        assert proc.claim_next_job('worker',require_metadata_verified=False)['id']==jid
        print('PASS: storage interruption preserves attempt budget, ownership and persistent retry cooldown')
        # The old attempt still has a complete source checkpoint; its unreferenced audio and render can be reclaimed.
        proc.mark_failed(jid,'worker',proc.get_job(jid)['claim_token'],'fixture failure',retryable=False)
        jid2=proc.add_job('authorized','12345678901','https://www.youtube.com/watch?v=12345678901',reuse_authorized=True)
        j=proc.claim_next_job('worker',require_metadata_verified=False)
        a=work/f'job_{jid2}'/f"attempt_{j['claim_token']}"
        for sub in ('raw','audio','clips','transcripts'): (a/sub).mkdir(parents=True)
        raw=a/'raw'/'source.mp4'; raw.write_bytes(b'checkpoint source')
        audio=a/'audio'/'source.wav'; audio.write_bytes(b'disposable audio')
        render=a/'clips'/'abandoned.mp4'; render.write_bytes(b'disposable render')
        (a/'source_checkpoint.json').write_text('{}'); (a/'transcripts'/'data.json').write_text('{}')
        proc.defer_for_storage(jid2,'worker',j['claim_token'],'Storage protection: budget')
        lock=ApplicationLock(Path(__file__).resolve().parents[1]/'data'/'shared_processing.lock')
        assert lock.acquire()
        try: assert prune_terminal_attempts(cleaner,0)==(0,0) and audio.exists()
        finally: lock.release()
        assert prune_terminal_attempts(cleaner,0)[0]==2
        assert raw.exists() and not audio.exists() and not render.exists() and (a/'transcripts'/'data.json').exists()
        print('PASS: active shared lock prevents cleanup; retry source and transcript retained, obsolete render/audio reclaimed')
        # Durable visibility hold, exact ID/channel checks, independent reservations retained.
        video=root/'manual.mp4'; video.write_bytes(b'media')
        pub.add_clip({'clip_id':'x','video_path':str(video),'title':'fixture','source_url':'https://www.youtube.com/watch?v=12345678901','duration':30},auto_approve=True)
        clip=pub.get_clips()[0]; qid=clip['id']; slot=(NOW+timedelta(days=1)).isoformat()
        recovery.begin_attempt(qid,video,clip['video_hash'],video.stat().st_size,CID,privacy_status='private',publish_at=slot)
        assert recovery.mark_completed(qid,'abcdefghijk',observed_privacy='public')
        recovery=UploadRecoveryManager(pub.database_path,clock=lambda:NOW)
        assert recovery.get_state(qid)['visibility_hold']==1
        assert pub.get_clip(qid)['youtube_video_id']=='abcdefghijk'
        wrong={'id':'abcdefghijk','snippet':{'channelId':'wrong'},'status':{'uploadStatus':'processed','privacyStatus':'private','publishAt':slot}}
        assert not verify_visibility_holds(API([wrong]),recovery,CID,NOW)
        correct=dict(wrong,snippet={'channelId':CID})
        assert not verify_visibility_holds(API([dict(correct,status={'uploadStatus':'processed','privacyStatus':'public'})]),recovery,CID,NOW)
        assert recovery.get_state(qid)['visibility_hold']==1
        app=SimpleNamespace(config=config,pub=config['publishing'],proc=config['processing'],processing=proc,orch={})
        assert any(w['stage']=='YouTube safety hold' for w in flow_warnings(app,'running',{}, {}, None,None,{}))
        assert verify_visibility_holds(API([correct]),recovery,CID,NOW)
        row=recovery.get_state(qid); assert not row['visibility_hold'] and row['publish_at']==slot and row['youtube_video_id']=='abcdefghijk'
        print('PASS: unexpected visibility hold survives restart, refuses wrong account/visibility, clears on exact remote schedule')
        path=root/'stage.log'; path.write_text('STAGE 7 — GENERATION REPORT',encoding='utf-8');assert stage_from_log(path)=='Handoff'
        print('PASS: final generation report recognized as handoff')
    # Run real worker method on an isolated object when its SDK imports exist.
    # Missing SDK is an explicit skip, not a mocked successful YouTube upload.
    try:
        from pipeline.publishing_worker import PublishingWorker
    except ModuleNotFoundError as exc:
        print('SKIP worker maintenance/gate unit check: missing',exc.name)
    else:
        with TemporaryDirectory() as worker_td:
            worker=PublishingWorker.__new__(PublishingWorker)
            worker.publishing_config={'enabled':True,'auto_upload':False}
            worker._config_root=Path(worker_td).resolve()
            worker.config={'source_acquisition':'legacy_development','publishing':worker.publishing_config}
            worker.application_lock=Mock();worker.application_lock.acquire.return_value=True
            worker.cleanup_media=Mock();worker.refresh_upload_gate=Mock()
            worker._process_once_locked=Mock(side_effect=AssertionError('maintenance must not upload'))
            assert worker.process_once(execute=False,maintenance=True)=='maintenance_only'
            worker.cleanup_media.assert_called_once();worker.application_lock.release.assert_called_once()
            worker.refresh_upload_gate.assert_not_called()
            print('PASS: maintenance-only worker invokes cleanup but cannot enter upload flow')
    print('ALL V1.4 STABILITY AUDIT CHECKS PASSED')

if __name__=='__main__': main()
