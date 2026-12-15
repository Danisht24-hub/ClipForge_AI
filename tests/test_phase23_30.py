"""Consolidated offline alpha integration tests. Synthetic media and temporary databases only."""
import copy
import http.client
import json
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from unittest.mock import patch
from datetime import datetime, timezone

import cv2
import numpy as np
import soundfile as sf
import yaml
from clipforge import configure
from pipeline.analytics import PerformanceAnalytics
from pipeline.channel_profiles import create_profile
from pipeline.dashboard import Dashboard, make_handler
from pipeline.duplicate_intelligence import DuplicateIndex, compare, index_registered_metadata, suspected
from pipeline.highlight_detection_v3 import HighlightDetectorV3
from pipeline.processing_queue import ProcessingQueue
from pipeline.publishing_handoff import PublishingHandoff
from pipeline.publishing_queue import PublishingQueue
from pipeline.smart_reframe import ReframePlan, crop_filter, estimate_reframe
from pipeline.source_config import SourceConfig, SourceConfigManager
from pipeline.source_registry import SourceRegistry
from pipeline.video_editor import VideoEditor

ROOT=Path(__file__).resolve().parents[1]


def ffmpeg(*args):
    subprocess.run(['ffmpeg','-nostdin','-hide_banner','-loglevel','error','-y',*map(str,args)],check=True,timeout=45)


def fails(fn,exc=ValueError):
    try: fn()
    except exc: return
    raise AssertionError('Expected rejection')


def config_at(root):
    c=yaml.safe_load((ROOT/'config.example.yaml').read_text(encoding='utf-8'))
    c['source_monitor'].update(database_path=str(root/'sources.db'),sources_file=str(root/'sources.yaml'),enabled=False)
    c['processing'].update(database_path=str(root/'processing.db'),workspace_directory=str(root/'work'),log_directory=str(root/'process-logs'),enabled=False,auto_enqueue=False,auto_process=False)
    c['publishing'].update(database_path=str(root/'publishing.db'),storage_directory=str(root/'store'),worker_lock=str(root/'publish.lock'),log_directory=str(root/'publish-logs'),auto_upload=False,auto_approve=False,channel_id='default',upload_interval_hours=0,max_uploads_per_day=20)
    c['orchestrator'].update(enabled=False,instance_lock=str(root/'orchestrator.lock'),state_file=str(root/'state.json'),log_directory=str(root/'orchestrator-logs'))
    c['pipeline']['paths']['clips']=str(root/'clips')
    c['youtube']['expected_channel_id']='UC'+'a'*22
    c['duplicates']={'enabled':True}
    (root/'sources.yaml').write_text('version: 1\nsources: []\n',encoding='utf-8')
    (root/'clips').mkdir()
    return c


def clip_metadata(path,clip_id,title=None,**kwargs):
    return dict(video_path=str(path),clip_id=clip_id,title=title or clip_id,duration=6,**kwargs)


def test_duplicates_and_handoff(root,c,first,second,third):
    queue=PublishingQueue(c['publishing']['database_path'])
    first_meta=clip_metadata(first,'first',title='<script>alert(1)</script>',source_url='https://www.youtube.com/watch?v=abcdefghijk',start=2,end=8,transcript='this is a longer example transcript about practical local video processing and testing safely')
    second_meta=clip_metadata(second,'second')
    assert queue.add_clip(first_meta)
    assert not queue.add_clip(first_meta)
    assert queue.add_clip(second_meta)
    a,b=queue.get_clips()
    index=DuplicateIndex(queue.database_path)
    assert index_registered_metadata(queue,[first_meta,second_meta],'default')==2
    assert not index.inspect(a)['matches']
    result=index.inspect(b)
    assert result['matches'] and result['matches'][0]['queue_id']==a['id'],result
    assert result['matches'][0]['scores'].get('visual',0)>.85
    assert not result['reviewed']; assert index.review(b['id']); assert index.inspect(b)['reviewed']
    assert not index.review(a['id'])
    assert DuplicateIndex(queue.database_path).inspect(b)['reviewed']
    # Different channel namespace never matches the first channel.
    assert queue.add_clip(clip_metadata(first,'other-channel'),channel_id='other')
    other=[x for x in queue.get_clips() if x['channel_id']=='other'][0]
    assert not index.inspect(other)['matches']
    # Source overlap and text evidence are independently recognized.
    with queue.connect() as con:
        fp=json.loads(con.execute('SELECT fingerprint FROM clip_fingerprints WHERE queue_id=?',(a['id'],)).fetchone()[0])
    altered=dict(fp,hash='different',frames=[],audio=[])
    s=compare(fp,altered); assert s['overlap']==1 and s['text']==1 and suspected(s)
    # Simulate an authorized completed job and real automatic handoff.
    source_id='fixture'; source_channel='UC'+'b'*22; vid='bbbbbbbbbbb'; url='https://www.youtube.com/watch?v='+vid
    (root/'sources.yaml').write_text(yaml.safe_dump({'version':1,'sources':[{'id':source_id,'name':'fixture','enabled':True,'reuse_authorized':True,'channel_id':source_channel,'detector':'v3'}]}),encoding='utf-8')
    reg=SourceRegistry(c['source_monitor']['database_path']); reg.register_source(source_id,'fixture',channel_id=source_channel); reg.register_video(source_id,vid,url,status='processed')
    proc=ProcessingQueue(c['processing']['database_path']); jid=proc.add_job(source_id,vid,url,detector='v3',reuse_authorized=True); job=proc.claim_next_job('test-worker',require_metadata_verified=False)
    workspace=root/'work'/'attempt'; (workspace/'clips').mkdir(parents=True)
    output=workspace/'clips'/'third.mp4'; output.write_bytes(third.read_bytes())
    meta=clip_metadata(output,'third',source_url=url,start=0,end=6,transcript='different synthetic video')
    metadata_path=workspace/'metadata.json'; metadata_path.write_text(json.dumps([meta]),encoding='utf-8')
    report={'clips_generated':1,'metadata_generated':1,'clips':[{'video':str(output)}],'publishing_metadata_path':str(metadata_path)}
    assert proc.mark_completed(jid,'test-worker',job['claim_token'],{'metadata_verified':True,'workspace':str(workspace),'source_metadata':{'video_id':vid,'video_url':url,'channel_id':source_channel},'report':report})
    handoff=PublishingHandoff(c); res=handoff.run_once(); assert res.completed==1 and res.clips_added==1,res
    assert handoff.run_once().scanned==0
    new=[q for q in queue.get_clips() if q['clip_id']=='third'][0]
    assert new['status']=='pending_review' and any(x['queue_id']==new['id'] for x in index.list())
    assert queue.approve_clip(a['id']); assert queue.mark_uploading(a['id']); assert queue.mark_uploaded(a['id'],'abcdefghijk','https://www.youtube.com/watch?v=abcdefghijk')
    print('PASS: cross-render duplicate review, persistent evidence, channel scope, and authorized handoff')
    return a,b


def test_profiles(root,c):
    sandbox=root/'profiles-test'; sandbox.mkdir(); template=copy.deepcopy(c)
    original=copy.deepcopy(template)
    one=create_profile(sandbox,'one','UC'+'x'*22,template,2,3)
    two=create_profile(sandbox,'two','UC'+'y'*22,template,5,1)
    a=yaml.safe_load(one.read_text(encoding='utf-8')); b=yaml.safe_load(two.read_text(encoding='utf-8'))
    assert template==original
    for section,key in [('publishing','database_path'),('publishing','worker_lock'),('youtube','token_path'),('processing','database_path'),('source_monitor','database_path'),('orchestrator','instance_lock')]: assert a[section][key]!=b[section][key]
    assert not a['publishing']['auto_approve'] and not a['publishing']['auto_upload'] and not a['processing']['auto_process'] and not a['orchestrator']['enabled']
    assert a['publishing']['max_uploads_per_day']==2
    assert SourceConfigManager(a['source_monitor']['sources_file']).load()==[]
    fails(lambda:create_profile(sandbox,'three','UC'+'x'*22,template))
    fails(lambda:create_profile(sandbox,'../oops','UC'+'z'*22,template))
    print('PASS: isolated channel profiles, credentials, policies, and safe defaults')


class FakeAPI:
    def __init__(self,channel): self.channel=channel; self.views=10; self.calls=0; self.video_channel=channel
    def channels(self): return self
    def videos(self): return self
    def list(self,**kwargs):
        self.calls+=1
        if kwargs.get('mine'): result={'items':[{'id':self.channel}]}
        else: result={'items':[{'id':'abcdefghijk','snippet':{'channelId':self.video_channel},'statistics':{'viewCount':str(self.views),'likeCount':'2','commentCount':'1'},'status':{'privacyStatus':'private'}}]}
        class Response:
            def execute(self): return result
        return Response()


def test_analytics(c):
    api=FakeAPI(c['youtube']['expected_channel_id']); stats=PerformanceAnalytics(c)
    # Force consecutive observations to have the same wall-clock timestamp.
    # Windows can return identical clock values for fast calls; both must persist.
    frozen=datetime.now(timezone.utc)
    with patch('pipeline.analytics.datetime') as clock:
        clock.now.return_value=frozen
        assert stats.fetch(api)=={'observed':1,'missing_or_wrong_channel':0}
        api.views=15; assert stats.fetch(api)['observed']==1
        row=stats.report()[0]; assert row['views']==15 and row['likes']==2 and 'view_delta' not in row and 'interaction_rate' not in row
        assert stats.fetch(api)['observed']==1
        assert stats.report()[0]['views']==15
    with stats.queue.connect() as con:
        snapshots=con.execute('SELECT observed_at,views FROM analytics_snapshots ORDER BY id').fetchall()
    assert [r['views'] for r in snapshots]==[10,15,15]
    assert len({r['observed_at'] for r in snapshots})==3
    api.video_channel='wrong'; assert stats.fetch(api)['missing_or_wrong_channel']==1
    api.channel='wrong'; fails(lambda:stats.fetch(api)); assert stats.report()[0]['views']==15
    print('PASS: raw analytics snapshots and channel isolation')


def test_v3_and_reframe(root,c,video):
    wav=root/'audio.wav'; sf.write(wav,(.15*np.sin(np.arange(6*8000)*2*np.pi*440/8000)*np.linspace(.2,1,6*8000)).astype('float32'),8000)
    words=['Practical','video','editing','creates','useful','captions','Then','motion','analysis','identifies','interesting','moments','Finally','automated','testing','protects','local','workflows']
    segments=[]
    for i in range(3):
        items=[{'word':w,'start':i*2+j/3,'end':i*2+(j+1)/3,'probability':.95} for j,w in enumerate(words[i*6:i*6+6])]
        segments.append({'start':i*2,'end':i*2+2,'text':' '.join(w['word'] for w in items),'words':items})
    transcript={'duration':6.,'segments':segments}
    cfg=dict(c['highlights_v2'],min_duration=2,max_duration=4,candidate_durations=[3],scan_step=1,min_score=0,max_clips=2,boundary_tolerance=0)
    selected=HighlightDetectorV3(cfg,dict(c['visual_analysis'],sample_interval=.5)).detect(transcript,wav,video_path=video)
    assert selected and all(2<=x['duration']<=4 and 'visual_activity' in x['features'] and 'lexical_distinctiveness' in x['features'] for x in selected)
    assert SourceConfig(id='s',name='s',detector='v3').validate().detector=='v3'
    plan=ReframePlan(((0.,.3),(1.,.6),(2.,.5)),.8); cropped=root/'crop.mp4'
    ffmpeg('-i',video,'-t','2','-filter_complex',crop_filter(plan,180,320),'-map','[vertical]','-an','-c:v','libx264','-threads','2',cropped)
    cap=cv2.VideoCapture(str(cropped)); ok,frame=cap.read(); cap.release(); assert ok and frame.shape[:2]==(320,180)
    blank=root/'blank.mp4'; ffmpeg('-f','lavfi','-i','color=c=black:s=320x180:r=10:d=6','-c:v','libx264','-threads','2',blank)
    assert estimate_reframe(blank,0,5,180,320) is None
    # Exercise the real CPU render path with adaptive-layout fallback and ASS captions.
    rc=copy.deepcopy(c); rc['video'].update(width=180,height=320,fps=10,encoder='libx264',fallback_encoder='libx264'); rc['layout']['mode']='smart_crop'; rc['subtitles']['font_size']=54
    rendered=VideoEditor(rc).render_clip(blank,transcript,dict(selected[0],start=0.,end=3.,rank=1),root/'rendered')
    assert rendered['layout']=='blurred_background_fallback' and Path(rendered['video']).is_file() and Path(rendered['subtitles']).is_file()
    print('PASS: V3 multimodal scoring, real FFmpeg dynamic crop, fallback render, and subtitle isolation')


def test_dashboard(root,c,first,a,b):
    config=root/'config.yaml'; config.write_text(yaml.safe_dump(c),encoding='utf-8'); app=Dashboard(root,config)
    server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(app)); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    def request(method,path,body=None,headers=None):
        conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=10)
        try:
            conn.request(method,path,body=body,headers=headers or {}); r=conn.getresponse(); return r.status,r.read()
        finally: conn.close()
    try:
        status,data=request('GET','/'); assert status==200 and b'&lt;script&gt;' in data and b'<script>alert(1)</script>' not in data
        status,data=request('GET','/api/status'); assert status==200 and b'session_uri' not in data and b'token_path' not in data
        assert request('GET','/',headers={'Host':'attacker.invalid'})[0]==403
        status,data=request('GET',f'/preview?id={a["id"]}',headers={'Range':'bytes=0-31'}); assert status==206 and data==first.read_bytes()[:32]
        assert request('POST','/action',urlencode({'token':'bad','action':'approve','id':b['id']}),{'Content-Type':'application/x-www-form-urlencoded'})[0]==403
        assert request('POST','/action',urlencode({'token':app.token,'action':'approve','id':b['id']}),{'Content-Type':'application/x-www-form-urlencoded','Origin':'http://attacker.invalid'})[0]==403
        assert request('POST','/action',urlencode({'token':app.token,'action':'approve','id':b['id']}),{'Content-Type':'application/x-www-form-urlencoded'})[0]==303
        assert app.queue.get_clip(b['id'])['status']=='approved'
        fails(app.start)
        outside=root/'outside.mp4'; outside.write_bytes(b'not permitted'); assert app.queue.add_clip(clip_metadata(outside,'outside')); outside_id=[x for x in app.queue.get_clips() if x['clip_id']=='outside'][0]['id']
        assert request('GET',f'/preview?id={outside_id}')[0]==404
        assert app.queue.reject_clip(outside_id)
    finally: server.shutdown(); server.server_close(); thread.join(timeout=5)
    # Configure never replaces existing authorization/automation settings.
    original=copy.deepcopy(c); original.pop('duplicates'); original.pop('analytics',None); original.pop('highlights_v3',None)
    config.write_text(yaml.safe_dump(original),encoding='utf-8'); configure(config); result=yaml.safe_load(config.read_text(encoding='utf-8'))
    assert all(result[k]==v for k,v in original.items()) and result['duplicates']['enabled'] is True and result['analytics']['enabled'] is False
    print('PASS: real loopback HTTP dashboard, scoped previews, CSRF protection, approvals, and safe configuration')


def test_worker_gate(c,b):
    try:
        from pipeline.publishing_worker import PublishingWorker
    except ModuleNotFoundError as e:
        if e.name in ('googleapiclient','google','httplib2','google_auth_oauthlib','google_auth_httplib2'):
            print('SKIP: publishing-worker gate (Google client dependencies absent)'); return False
        raise
    config=copy.deepcopy(c); config['publishing']['auto_upload']=True
    worker=PublishingWorker(config)
    # Clear the duplicate acknowledgment to exercise the real gate before any HTTP request.
    with worker.queue.connect() as con: con.execute('UPDATE clip_fingerprints SET reviewed=0 WHERE queue_id=?',(b['id'],))
    with patch.object(worker.uploader,'connect',side_effect=AssertionError('No remote calls')),patch.object(worker.authorization,'verify',return_value=(True,None)):
        assert worker.process_once(execute=True)=='duplicate_review_required'
    assert worker.queue.get_clip(b['id'])['status']=='approved'
    print('PASS: actual publishing worker blocks suspected duplicate before OAuth or upload')
    return True


def main():
    with TemporaryDirectory() as tmp:
        root=Path(tmp); c=config_at(root)
        first=root/'clips'/'first.mp4'; second=root/'clips'/'second.mp4'; third=root/'clips'/'third.mp4'
        ffmpeg('-f','lavfi','-i','testsrc2=size=320x180:rate=12','-f','lavfi','-i','sine=frequency=440:sample_rate=8000','-t','6','-c:v','libx264','-threads','2','-c:a','aac',first)
        ffmpeg('-i',first,'-vf','scale=160:90','-c:v','libx264','-threads','2','-crf','28','-c:a','aac',second)
        ffmpeg('-f','lavfi','-i','smptebars=size=320x180:rate=12','-t','6','-c:v','libx264','-threads','2',third)
        a,b=test_duplicates_and_handoff(root,c,first,second,third)
        test_profiles(root,c); test_analytics(c); test_v3_and_reframe(root,c,first); test_dashboard(root,c,first,a,b)
        tested=test_worker_gate(c,b)
        print('ALL 5 CORE ADVANCED ALPHA GROUPS PASSED; publishing-worker gate '+('PASSED' if tested else 'SKIPPED'))
        print('Windows Task Scheduler, live OAuth/API calls, and full unattended operation are not tested by this suite.')

        # Close logging handlers before Windows temporary-directory cleanup
        import logging
        logging.shutdown()

if __name__=='__main__': main()
