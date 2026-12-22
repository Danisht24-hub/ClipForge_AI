"""Offline reproduction of paused uploads and sport/IRL backlog holds."""
import copy
import json
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch
import yaml
from pipeline.backlog_quality import promote_pending, _attempted
from pipeline.intelligent_editing import classify, eligible, evidence_path, digest
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.processing_queue import ProcessingQueue
from pipeline.source_registry import SourceRegistry
import subprocess

def fixture(path,color=False):
    path.parent.mkdir(parents=True,exist_ok=True)
    source=('color=black:size=1080x1920:rate=2' if color else 'testsrc2=size=1080x1920:rate=2')
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',source,'-f','lavfi','-i','sine=frequency=440','-t','31','-c:v','libx264','-threads','2','-preset','ultrafast','-c:a','aac',str(path)],check=True,timeout=90)

ROOT=Path(__file__).resolve().parents[1]

def main():
    assert classify('I SIGNED to MANCHESTER UNITED..')['category']=='sports'
    assert classify('IShowSpeed at WWE Raw')['category']=='sports'
    assert classify('Manchester United FIFA gameplay')['category']=='gaming'
    assert classify('IRL gaming vlog')['confidence']=='low'
    assert classify('Random stream')['confidence']=='low'
    with tempfile.TemporaryDirectory() as td:
        root=Path(td).resolve(); ws=root/'work'; work=ws/'job_1'/'attempt_a'
        c=yaml.safe_load((ROOT/'config.example.yaml').read_text())
        c['publishing'].update(enabled=True,auto_upload=True,channel_id='default',database_path=str(root/'pub.db'),worker_lock=str(root/'pub.lock'))
        c['processing'].update(database_path=str(root/'proc.db'),workspace_directory=str(ws))
        c['source_monitor'].update(database_path=str(root/'src.db'),sources_file=str(root/'sources.yaml'))
        c['editing_v12']={'enabled':True,'pause_uploads':True,'niche':'gaming','require_manual_review':False}
        c['automation_policy']={'enabled':True,'mode':'automatic_public','min_duration':30,'max_duration':60}
        c['duplicates']={'enabled':False}
        cid='UC'+'x'*22; vid='abcdefghijk'; url='https://www.youtube.com/watch?v='+vid
        (root/'sources.yaml').write_text(yaml.safe_dump({'version':1,'sources':[dict(id='fixture',name='Fixture sports',channel_id=cid,enabled=True,reuse_authorized=True,category='gaming')]}))
        registry=SourceRegistry(c['source_monitor']['database_path']); registry.register_source('fixture','Fixture sports',channel_id=cid); registry.register_video('fixture',vid,url,status='processed')
        q=ProcessingQueue(c['processing']['database_path']); q.add_job('fixture',vid,url,title='IShowSpeed at WWE Raw',category='gaming',reuse_authorized=True)
        job=q.claim_next_job('worker',require_metadata_verified=False)
        good=work/'clips'/'good.mp4'; bad=work/'clips'/'black.mp4'; fixture(good); fixture(bad,color=True)
        assert q.mark_completed(job['id'],'worker',job['claim_token'],dict(metadata_verified=True,report=dict(source_url=url,clips=[dict(video=str(p),start=0,end=31) for p in (good,bad)])))
        pub=PublishingQueue(c['publishing']['database_path']); recovery=UploadRecoveryManager(pub.database_path)
        legacy=work/'clips'/'legacy.mp4'; legacy.write_bytes(b'legacy fixture')
        for i,p in enumerate((legacy,good,bad)):
            assert pub.add_clip(dict(clip_id=str(i),title='Fixture',video_path=str(p),source_url=url,duration=31))
            if p==legacy: continue
            evidence_path(p).write_text(json.dumps(dict(version=1,channel='default',source_url=url,sha256=digest(p),decision=dict(review_reasons=['content type uncertain'],source_visual={'pass':True},classification={'category':'general','confidence':'low'}),actual_layout='blurred_background',output_audio={'pass':True},passed=False)))
        manual=copy.deepcopy(c);manual['editing_v12']['require_manual_review']=True
        assert promote_pending(manual,pub,recovery)==0
        disabled=copy.deepcopy(c);disabled['automation_policy']['enabled']=False
        assert promote_pending(disabled,pub,recovery)==0
        assert promote_pending(c,pub,recovery)==1
        assert pub.get_clip(1)['status']=='pending_review'
        assert pub.get_clip(2)['status']=='approved'
        assert pub.get_clip(3)['status']=='pending_review'
        assert not eligible(c,pub.get_clip(2)) # upload gate stays closed
        opened=copy.deepcopy(c);opened['editing_v12']['pause_uploads']=False
        assert eligible(opened,pub.get_clip(2))
        assert not recovery.get_states()
        print('PASS: real SQLite and FFmpeg: paused automatic review, sports classification, legacy and black media held, no upload state')
        # A strong existing duplicate match must not be promoted or marked reviewed.
        with pub.connect() as db: db.execute("UPDATE publishing_queue SET status='pending_review' WHERE id=2")
        c['duplicates']['enabled']=True; _attempted.clear()
        with patch('pipeline.duplicate_intelligence.DuplicateIndex.inspect',return_value={'matches':[{'queue_id':1}],'reviewed':False}):
            assert promote_pending(c,pub,recovery)==0
        assert pub.get_clip(2)['status']=='pending_review'
        assert not recovery.get_states()
        print('PASS: unresolved duplicates remain held, no recovery reservations')
        # Exercise actual worker control flow if SDK imports are available.
        try:
            from pipeline.publishing_worker import PublishingWorker
        except ModuleNotFoundError as exc:
            print('SKIP worker control flow: missing',exc.name)
        else:
            worker=PublishingWorker.__new__(PublishingWorker); worker.config=c
            worker._config_root=root
            worker.publishing_config=c['publishing']; worker.youtube_config=c['youtube']
            worker.queue=pub; worker.recovery=recovery; worker.logger=Mock()
            worker.application_lock=Mock(); worker.application_lock.acquire.return_value=True
            worker.cleanup_media=Mock(); worker.review_pending_locally=Mock()
            worker.refresh_upload_gate=Mock(return_value=False)
            worker._process_once_locked=Mock(side_effect=AssertionError('paused upload flow entered'))
            assert worker.process_once(execute=True)=='editing_review_pause'
            worker.review_pending_locally.assert_called_once(); worker._process_once_locked.assert_not_called()
            worker.application_lock.release.assert_called_once()
            worker.review_pending_locally.reset_mock(); worker.refresh_upload_gate.reset_mock()
            worker.process_once(execute=False,maintenance=True)
            worker.review_pending_locally.assert_not_called();worker.refresh_upload_gate.assert_not_called()
            print('PASS: worker paused review and maintenance cannot enter upload flow')
    print('ALL REVIEW / UPLOAD SEPARATION CHECKS PASSED')

if __name__=='__main__': main()
