"""Verified unclassified content may use an intact layout; all other gates remain."""
import copy
import json
import tempfile
from pathlib import Path
from unittest.mock import patch
import yaml
from pipeline.backlog_quality import promote_pending, _attempted
from pipeline.intelligent_editing import source_classification, uncategorized_full_frame_allowed, decide, eligible, evidence_path, digest
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.processing_queue import ProcessingQueue
from pipeline.source_registry import SourceRegistry
import subprocess

ROOT=Path(__file__).resolve().parents[1]
TEXT='We walked up to the door and found an enormous surprise waiting right there.'
TITLE='I Opened The Biggest Mystery Box'

def fixture(path,black=False,frequency=440):
    path.parent.mkdir(parents=True,exist_ok=True)
    src='color=black:size=1080x1920:rate=2' if black else 'testsrc2=size=1080x1920:rate=2'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',src,'-f','lavfi','-i',f'sine=frequency={frequency}','-t','31','-c:v','libx264','-threads','2','-preset','ultrafast','-c:a','aac',str(path)],check=True,timeout=90)

def main():
    with tempfile.TemporaryDirectory() as td:
        root=Path(td).resolve(); ws=root/'work'; work=ws/'job_1'/'attempt_a'
        c=yaml.safe_load((ROOT/'config.example.yaml').read_text())
        c['publishing'].update(enabled=True,auto_upload=True,channel_id='default',database_path=str(root/'pub.db'),worker_lock=str(root/'pub.lock'))
        c['processing'].update(database_path=str(root/'proc.db'),workspace_directory=str(ws))
        c['source_monitor'].update(database_path=str(root/'src.db'),sources_file=str(root/'sources.yaml'))
        c['editing_v12']={'enabled':True,'pause_uploads':False,'niche':'gaming','require_manual_review':False}
        c['automation_policy']={'enabled':True,'mode':'automatic_public','min_duration':30,'max_duration':60}
        c['duplicates']={'enabled':False}
        cid='UC'+'x'*22; vid='abcdefghijk'; url='https://www.youtube.com/watch?v='+vid
        ctx=dict(title=TITLE,category='irl',verified_category='irl',url=url)
        d=source_classification(c,ctx,TEXT)
        assert d['confidence']=='low'
        assert uncategorized_full_frame_allowed(c,ctx,TEXT,d,'blurred_background')
        assert not uncategorized_full_frame_allowed(c,ctx,TEXT,d,'smart_crop')
        assert not uncategorized_full_frame_allowed(c,ctx,'',d,'original')
        assert not uncategorized_full_frame_allowed(c,dict(ctx,verified_category=None),TEXT,d,'original')
        assert not uncategorized_full_frame_allowed(c,ctx,TEXT+' Minecraft gameplay street interview',d,'original')
        assert not uncategorized_full_frame_allowed(c,ctx,TEXT+' podcast episode',d,'original')
        off=copy.deepcopy(c);off['editing_v12']['allow_uncategorized_full_frame']=False
        assert not uncategorized_full_frame_allowed(off,ctx,TEXT,d,'original')
        manual=copy.deepcopy(c);manual['editing_v12']['require_manual_review']=True
        assert not uncategorized_full_frame_allowed(manual,ctx,TEXT,d,'original')
        with patch('pipeline.intelligent_editing.sample_quality',return_value={'pass':True,'vertical':False}):
            new=decide(dict(c,_source_context=ctx),None,dict(start=0,end=31,transcript=TEXT))
            assert new['uncategorized_full_frame'] and not new['review_reasons']
        print('PASS: intact full-frame policy, no invented classification, conflicting cues, crop, missing transcript, settings opt-out')
        (root/'sources.yaml').write_text(yaml.safe_dump({'version':1,'sources':[dict(id='fixture',name='Fixture',channel_id=cid,enabled=True,reuse_authorized=True,category='irl')]}))
        registry=SourceRegistry(c['source_monitor']['database_path']); registry.register_source('fixture','Fixture',channel_id=cid); registry.register_video('fixture',vid,url,status='processed')
        q=ProcessingQueue(c['processing']['database_path']); q.add_job('fixture',vid,url,title=TITLE,category='irl',reuse_authorized=True)
        job=q.claim_next_job('worker',require_metadata_verified=False)
        good=work/'clips'/'good.mp4'; bad=work/'clips'/'black.mp4'; conflict=work/'clips'/'conflict.mp4'
        fixture(good); fixture(bad,black=True); fixture(conflict,frequency=660)
        paths=(good,bad,conflict); metadata=work/'publishing_metadata.json'
        metadata.write_text(json.dumps([dict(video_path=str(p),source_url=url,start=0,end=31,transcript=TEXT if p!=conflict else TEXT+' gameplay minecraft street interview') for p in paths]))
        assert q.mark_completed(job['id'],'worker',job['claim_token'],dict(workspace=str(work),metadata_verified=True,report=dict(source_url=url,publishing_metadata_path=str(metadata),clips=[dict(video=str(p),start=0,end=31) for p in paths])))
        pub=PublishingQueue(c['publishing']['database_path']); recovery=UploadRecoveryManager(pub.database_path)
        for i,p in enumerate(paths):
            assert pub.add_clip(dict(clip_id=str(i),title='Fixture',video_path=str(p),source_url=url,duration=31))
            evidence_path(p).write_text(json.dumps(dict(version=1,channel='default',source_url=url,sha256=digest(p),decision=dict(review_reasons=['content type uncertain'],source_visual={'pass':True},classification=d),actual_layout='original',output_audio={'pass':True},passed=False)))
        legacy=work/'clips'/'legacy.mp4';legacy.write_bytes(b'legacy')
        assert pub.add_clip(dict(clip_id='legacy',title='Legacy',video_path=str(legacy),source_url=url,duration=31))
        _attempted.clear(); assert promote_pending(c,pub,recovery,max_probes=10)==1
        assert pub.get_clip(1)['status']=='approved';assert eligible(c,pub.get_clip(1))
        assert not eligible(off,pub.get_clip(1))
        assert all(pub.get_clip(i)['status']=='pending_review' for i in (2,3,4))
        assert json.loads(evidence_path(good).read_text())['decision']['uncategorized_full_frame'] is True
        assert not recovery.get_states()
        print('PASS: real authorized SQLite/FFmpeg clip approved; black, conflicting and legacy clips held; no upload attempted')
        with pub.connect() as db: db.execute("UPDATE publishing_queue SET status='pending_review' WHERE id=1")
        _attempted.clear();c['duplicates']['enabled']=True
        with patch('pipeline.duplicate_intelligence.DuplicateIndex.inspect',return_value={'matches':[{'queue_id':99}],'reviewed':False}):
            assert promote_pending(c,pub,recovery,max_probes=10)==0
        assert pub.get_clip(1)['status']=='pending_review'
        assert not recovery.get_states()
        print('PASS: duplicate remains held')

if __name__=='__main__':main()
