"""Offline continuous-flow regression. Uses real temporary SQLite, no YouTube calls."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import json
import time
import yaml
from pipeline.continuous_flow import replenish, flow_warnings, stage_from_log, silence_limit
from pipeline.processing_queue import ProcessingQueue
from pipeline.source_registry import SourceRegistry
from pipeline.source_config import SourceConfig, SourceConfigManager
from pipeline.youtube_discovery import DiscoveredVideo
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.processing_scheduler import ProcessingScheduler
from pipeline.replacement_provenance import resolve_replacement
from pipeline.intelligent_editing import digest
from pipeline.lifecycle import backlog_status

CID='UC'+'a'*22; DEST='UC'+'b'*22
NOW=datetime(2026,12,5,9,tzinfo=timezone.utc)

class Discovery:
    def __init__(self, items): self.items=items
    def discover(self, source, **kwargs): return self.items


def main():
    with TemporaryDirectory() as tmp:
        root=Path(tmp); ws=root/'processing'; ws.mkdir(); logs=root/'logs'/'processing'; logs.mkdir(parents=True)
        src=SourceConfig('fixture','Authorized fixture',channel_id=CID,enabled=True,reuse_authorized=True,detector='v3')
        source_file=root/'sources.yaml';source_file.write_text(yaml.safe_dump({'version':1,'sources':[dict(src.__dict__)]}))
        manager=SourceConfigManager(source_file);manager.load()
        config={'processing':{'enabled':True,'auto_process':True,'auto_enqueue':True,'database_path':str(root/'proc.db'),'workspace_directory':str(ws),'log_directory':str(logs)}, 'source_monitor':{'database_path':str(root/'src.db'),'sources_file':str(source_file),'discover_videos':True},'publishing':{'enabled':True,'auto_upload':True,'channel_id':'podcast','database_path':str(root/'pub.db'),'privacy_status':'public'}, 'youtube':{'expected_channel_id':DEST,'privacy_status':'public'},'automation_policy':{'mode':'automatic_public','enabled':True,'public_channel_consent':DEST},'editing_v12':{'enabled':True,'pause_uploads':False},'duplicates':{'enabled':True},'lifecycle':{'schedule':True,'schedule_channel':DEST,'protect':False,'publish_times':['10:00','14:00','18:00'],'backlog_days':7}}
        registry=SourceRegistry(root/'src.db');registry.register_source(src.id,src.name,channel_id=CID);registry.mark_initialized(src.id)
        q=ProcessingQueue(root/'proc.db');pub=PublishingQueue(root/'pub.db');UploadRecoveryManager(pub.database_path)
        worker=SimpleNamespace(config=config,settings=config['source_monitor'],registry=registry,config_manager=manager)
        def v(i):
            vid=str(i).zfill(11)
            return DiscoveredVideo(src.id,vid,'fixture','https://www.youtube.com/watch?v='+vid,channel_id=CID,duration_seconds=600,published_at=(NOW-timedelta(days=i)).isoformat(),availability='public')
        a,b,c=v(1),v(2),v(3)
        registry.register_video(src.id,a.video_id,a.video_url,duration_seconds=600,status='baseline')
        with patch('pipeline.youtube_discovery.YouTubeDiscoveryEngine',return_value=Discovery([a,b,c])):
            assert replenish(worker,src,NOW).startswith('Historical backfill released')
            assert registry.get_video(a.video_id)['status']=='discovered'
            assert registry.get_video(b.video_id)['status']=='baseline'
            assert 'awaiting scheduler' in replenish(worker,src,NOW)
            scheduler=ProcessingScheduler(config,registry=registry,queue=q,config_manager=manager)
            assert scheduler.run_once().enqueued==1
            job=q.claim_next_job('test',require_metadata_verified=False)
            assert job and job['video_id']==a.video_id
            # Permanent auth challenge, do not retry same job or immediate historical probe.
            q.mark_failed(job['id'],'test',job['claim_token'],'Source authentication required',retryable=False)
            scheduler.synchronize_job(q.get_job(job['id']))
            assert 'challenge' in replenish(worker,src,datetime.now(timezone.utc))
            # Expired cooldown allows a fresh, independent authorized source video.
            worker._flow_scan.clear()
            assert replenish(worker,src,datetime.now(timezone.utc)+timedelta(hours=1)).startswith('Historical backfill released')
            assert registry.get_video(b.video_id)['status']=='discovered'
            assert q.get_job(job['id'])['status']=='failed'
            assert scheduler.run_once().enqueued==1
        # Preserve exact source provenance for a regenerated render; reject wrong IDs/hash.
        work=ws/'job_1'/'attempt_a'/'clips';work.mkdir(parents=True); original=work/'old.mp4';original.write_bytes(b'original fixture')
        url=a.video_url
        pub.add_clip(dict(clip_id='old',title='Old',video_path=str(original),source_url=url,duration=30),channel_id='podcast'); old=pub.get_clips()[0]
        newdir=ws/'regenerated'/f"q{old['id']}-012345abcd"/'clips';newdir.mkdir(parents=True); new=newdir/'new.mp4';new.write_bytes(b'render replacement fixture')
        pub.add_clip(dict(clip_id='new',title='New',video_path=str(new),source_url=url,duration=30),channel_id='podcast'); clip=pub.get_clips()[-1]
        link=dict(status='regenerated_pending_review',old_queue_id=old['id'],new_queue_id=clip['id'],path=str(new)); marker=newdir.parent/'replacement.json';marker.write_text(json.dumps(link))
        report={'source_url':url,'clips':[dict(video=str(original),start=10,end=40)]}; verified_job=dict(job,status='completed',metadata_verified=True)
        assert resolve_replacement(config,clip,verified_job,report)==report['clips'][0]
        marker.write_text(json.dumps(dict(link,new_queue_id=999)));assert resolve_replacement(config,clip,verified_job,report) is None
        marker.write_text(json.dumps(link));new.write_bytes(b'changed');assert resolve_replacement(config,clip,verified_job,report) is None
        # Read-only dashboard detects missing supply, source access failure and held clips.
        app=SimpleNamespace(config=config,pub=config['publishing'],proc=config['processing'],processing=q,orch={'log_directory':str(root/'logs'/'orchestrator')})
        coverage=backlog_status(config,[],DEST,NOW)
        warnings=flow_warnings(app,'running',{'pending_review':2},{'failed':1},None,coverage,{})
        assert any(w['stage']=='Content supply' for w in warnings)
        assert any('authentication' in w['reason'] for w in warnings)
        assert any(w['stage']=='Quality / provenance' for w in warnings)
        # Real log stage parsing for the stage-specific watchdog.
        f=logs/'fixture.log'; f.write_text('[STAGE 1] Downloading video\n[download] 5%\n'); assert stage_from_log(f)=='Download'
        f.write_text('[STAGE 1] Downloading video\n[download] 100%\nSTAGE 2 — AI TRANSCRIPTION\n');assert stage_from_log(f)=='Transcription'
        assert silence_limit('Download')<silence_limit('Highlight detection')
        # Stale lease recovery (the caller must own exclusive resource and confirm stop).
        stale=ProcessingQueue(root/'stale.db',clock=lambda:NOW)
        stale.add_job(src.id,c.video_id,c.video_url,reuse_authorized=True)
        j=stale.claim_next_job('old',require_metadata_verified=False)
        stale.clock=lambda:NOW+timedelta(minutes=10)
        try: stale.recover_stale_jobs(confirmed_worker_stopped=False);raise AssertionError('Unsafe recovery')
        except RuntimeError: pass
        assert stale.recover_stale_jobs(confirmed_worker_stopped=True)[0]['status']=='retry_wait'
        print('PASS: bounded historical replenishment, existing job and authorization safeguards, auth cooldown, replacement provenance, dashboard warnings, stage parsing, stale lease recovery')

if __name__=='__main__': main()
