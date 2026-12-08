"""Offline reliability tests: actual SQLite and FFmpeg, simulated Windows contention."""
import copy
import json
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import yaml
from pipeline.orchestrator_state import OrchestratorState
from pipeline.intelligent_editing import sample_quality, digest, evidence_path, eligible, source_classification
from pipeline.backlog_quality import revalidate, promote_pending
from pipeline.processing_checkpoint import record_source, restore_source, record_transcript, restore_transcript
from pipeline.processing_queue import ProcessingQueue
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.source_registry import SourceRegistry
from pipeline.highlight_detection_v2 import HighlightDetectorV2
from pipeline.highlight_detection import HighlightDetector
from pipeline.dashboard import Dashboard
ROOT=Path(__file__).resolve().parents[1]

def raises(fn):
    try: fn()
    except (ValueError,RuntimeError,OSError): return
    raise AssertionError('Expected rejection')

def test_state(root):
    path=root/'state.json'; state=OrchestratorState(path); state.start(); old=path.read_bytes(); actual=Path.replace; calls=[]
    def replace(self,target):
        calls.append(1)
        if len(calls)<3: raise PermissionError('simulated WinError 5')
        return actual(self,target)
    with patch.object(Path,'replace',replace),patch('pipeline.orchestrator_state.time.sleep'):
        state.update_service('worker',status='running')
    assert len(calls)==3 and OrchestratorState.read(path)['services']['worker']['status']=='running'
    before=path.read_bytes()
    with patch.object(Path,'replace',side_effect=PermissionError('locked')),patch('pipeline.orchestrator_state.time.sleep'):
        state.record_error('temporary failure');assert path.read_bytes()==before
    state.update_statistics({'ok':1}); assert OrchestratorState.read(path)['statistics']['ok']==1
    print('PASS: transient and sustained Windows-style file lock; next heartbeat recovers')

def fixture(path,color=False,vertical=True):
    path.parent.mkdir(parents=True,exist_ok=True)
    size='1080x1920' if vertical else '320x180'
    source=(f'color=black:size={size}:rate=2' if color else f'testsrc2=size={size}:rate=2')
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',source,'-f','lavfi','-i','sine=frequency=440','-t','31','-c:v','libx264','-threads','2','-preset','ultrafast','-c:a','aac',str(path)],check=True,timeout=90)

def test_quality(root):
    c=yaml.safe_load((ROOT/'config.example.yaml').read_text()); ws=root/'processing'; cfg=root/'config.yaml'
    c['publishing'].update(channel_id='default',database_path=str(root/'pub.db'),worker_lock=str(root/'pub.lock'),storage_directory=str(root/'store'))
    c['processing'].update(database_path=str(root/'proc.db'),workspace_directory=str(ws))
    c['source_monitor'].update(database_path=str(root/'source.db'),sources_file=str(root/'sources.yaml'))
    c['editing_v12']={'enabled':True,'pause_uploads':False,'niche':'podcast','require_manual_review':False}
    c.setdefault('automation_policy',{}).update(mode='automatic_public',min_duration=30,max_duration=60)
    cfg.write_text(yaml.safe_dump(c)); cid='UC'+'x'*22; vid='abcdefghijk';url='https://www.youtube.com/watch?v='+vid
    (root/'sources.yaml').write_text(yaml.safe_dump({'version':1,'sources':[dict(id='fixture',name='Fixture podcast',channel_id=cid,enabled=True,reuse_authorized=True,category='podcast')]}))
    registry=SourceRegistry(c['source_monitor']['database_path']);registry.register_source('fixture','Fixture podcast',channel_id=cid);registry.register_video('fixture',vid,url,status='processed')
    queue=ProcessingQueue(c['processing']['database_path']);queue.add_job('fixture',vid,url,title='Sam Altman On AI Revolution',category='podcast',reuse_authorized=True)
    job=queue.claim_next_job('fixture-worker',require_metadata_verified=False); work=ws/'job_1'/'attempt_a'
    raw=work/'raw'/f'{vid}.mp4';fixture(raw,vertical=False);path=work/'clips'/'fixture.mp4';fixture(path);black=work/'clips'/'black.mp4';fixture(black,color=True)
    with patch('pipeline.intelligent_editing._opencv_sample_quality',side_effect=RuntimeError('decoder unavailable')):
        assert sample_quality(path,0,30)['pass'] and not sample_quality(black,0,30)['pass']
    assert queue.mark_completed(job['id'],'fixture-worker',job['claim_token'],dict(metadata_verified=True,report=dict(source_url=url,input_video=str(raw),clips=[dict(video=str(p),start=0,end=30) for p in (path,black)])))
    pub=PublishingQueue(c['publishing']['database_path']); recovery=UploadRecoveryManager(pub.database_path)
    for i,p in enumerate((path,black)):
        pub.add_clip(dict(clip_id=str(i),title='Fixture',video_path=str(p),source_url=url,duration=31))
        ev=dict(version=1,channel='default',source_url=url,sha256=digest(p),decision=dict(review_reasons=['content type uncertain','source visual samples insufficient','rendered visual samples insufficient'],source_visual={'pass':False},classification={'category':'general','confidence':'low'}),actual_layout='blurred_background',output_audio={'pass':True},passed=False)
        evidence_path(p).write_text(json.dumps(ev))
    good,bad=pub.get_clips();assert not eligible(c,good)
    assert promote_pending(c,pub,recovery)==1
    assert pub.get_clip(good['id'])['status']=='approved' and eligible(c,pub.get_clip(good['id']))
    assert pub.get_clip(bad['id'])['status']=='pending_review';raises(lambda:revalidate(c,bad,human=True))
    # Exercise real dashboard action: acceptance must promote the queue, not just sidecar.
    with pub.connect() as con: con.execute("UPDATE publishing_queue SET status='pending_review' WHERE id=?",(good['id'],))
    app=Dashboard(root,cfg,True);assert 'approved' in app.action('quality_review',good['id']);assert pub.get_clip(good['id'])['status']=='approved'
    assert source_classification(c,{'title':'Sam Altman On AI Revolution','verified_category':'podcast'},'')['category']=='podcast'
    assert source_classification(c,{'title':'Minecraft gameplay','verified_category':'podcast'},'')['category']=='gaming'
    print('PASS: independent FFmpeg fallback, real backlog promotion and manual dashboard queue transition, black render rejection')

def test_checkpoint(root):
    a=root/'job'/'attempt_a';b=root/'job'/'attempt_b';a.mkdir(parents=True);b.mkdir()
    metadata=SimpleNamespace(video_id='abcdefghijk',channel_id='fixture',duration_seconds=31)
    raw=a/'raw'/'fixture.mp4';raw.parent.mkdir();raw.write_bytes(b'checkpoint media fixture')
    e=record_source(a,raw,metadata);settings={'model':'small','device':'cpu','language':'auto'}
    t=a/'transcripts'/'fixture.json';t.parent.mkdir();t.write_text(json.dumps({'duration':31,'segments':[]}));record_transcript(a,t,settings)
    dst,prior,r=restore_source(b,metadata);assert dst.read_bytes()==raw.read_bytes() and prior==a and e['sha256']==r['sha256']
    assert not restore_transcript(b,r,dict(settings,model='medium'),'fixture')
    assert restore_transcript(b,r,settings,'fixture')
    q=ProcessingQueue(root/'shutdown.db');q.add_job('fixture','abcdefghijk','https://www.youtube.com/watch?v=abcdefghijk',reuse_authorized=True)
    j=q.claim_next_job('worker',require_metadata_verified=False);assert q.release_interrupted(j['id'],'worker',j['claim_token']);assert q.get_job(j['id'])['attempts']==0 and q.get_job(j['id'])['status']=='pending'
    print('PASS: completed source/transcript checkpoint reuse, changed settings invalidation, orderly shutdown preserves retry budget')

def test_index():
    cfg=yaml.safe_load((ROOT/'config.example.yaml').read_text())['highlights_v2']; detector=HighlightDetectorV2(cfg)
    t={'duration':200,'segments':[{'start':i,'end':i+1,'words':[{'start':i,'end':i+.5,'word':str(i)}]} for i in range(200)]}
    detector._prepare_index(t)
    for start in range(50): assert detector.get_words(t,start,start+31)==HighlightDetector.get_words(t,start,start+31)
    print('PASS: indexed transcript scanning preserves legacy window word selection')

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as td:
        root=Path(td);test_state(root);test_quality(root);test_checkpoint(root);test_index()
    print('ALL V1.3 LAPTOP OFFLINE CHECKS PASSED')
