"""Offline Pro editor integration; uses real FFmpeg and HTTP, no external API/model downloads."""
import copy
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import yaml
from pipeline.creator_jobs import CreatorJobs,run_job,write_json,read_json
from pipeline.creator_edit import bounds,apply_edits,manual_highlight,words_in,VERSION,Cancelled,check_cancel
from pipeline.creator_brand import build_outro
from pipeline.creative_editor import probe_duration
from pipeline.dashboard import Dashboard,make_handler
from pipeline.highlight_detection_v3 import HighlightDetectorV3

ROOT=Path(__file__).resolve().parents[1]

class FakeProcess:
    def poll(self): return None

def rejects(f):
    try: f()
    except (ValueError,RuntimeError): return
    raise AssertionError('Expected rejection')

def main():
    rejects(lambda:bounds(float('nan'),10,20)); rejects(lambda:bounds(0,121,200)); rejects(lambda:bounds(1,2,1.5))
    with tempfile.TemporaryDirectory() as d:
        p=Path(d); cfg=yaml.safe_load((ROOT/'config.example.yaml').read_text(encoding='utf-8'))
        cfg['video'].update(width=180,height=320,fps=10,encoder='libx264',fallback_encoder='libx264')
        cfg['quality']['min_highlight_score']=0.99
        cfg['publishing'].update(database_path=str(p/'publish.db'),worker_lock=str(p/'publish.lock'),storage_directory=str(p/'store'),auto_upload=False)
        cfg['processing'].update(database_path=str(p/'process.db'),workspace_directory=str(p/'processing'))
        cfg['source_monitor']['database_path']=str(p/'sources.db'); cfg['orchestrator'].update(instance_lock=str(p/'orchestrator.lock'),state_file=str(p/'orchestrator.json'))
        cfg['paths']['raw']=str(p/'raw'); cfg['pipeline']['paths']['clips']=str(p/'clips'); (p/'raw').mkdir()
        config=p/'config.yaml'; config.write_text(yaml.safe_dump(cfg),encoding='utf-8'); before=config.read_bytes()
        video=p/'raw'/'fixture.mp4'
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','lavfi','-i','testsrc2=size=320x180:rate=10','-f','lavfi','-i','sine=frequency=440','-t','8','-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',str(video)],check=True,timeout=30)
        jobs=CreatorJobs(p,config)
        with patch.object(CreatorJobs,'launch_worker',return_value=FakeProcess()):
            parent=jobs.submit({'source_type':'local','local':video.name,'authorized':'yes','category':'podcast'})
        work=jobs.job(parent); (work/'transcripts').mkdir(); data={'duration':8.0,'language':'en','segments':[{'start':0,'end':7.5,'text':'old example text','words':[{'word':'old','start':1.2,'end':1.8},{'word':'example','start':2.0,'end':2.6},{'word':'text','start':3.2,'end':3.8},{'word':'outside','start':6.,'end':6.7}]}]}
        write_json(work/'transcripts'/'input.json',data); write_json(work/'state.json',{'status':'completed','clips':[]})
        oldbytes=(work/'transcripts'/'input.json').read_bytes(); edits=[dict(segment=0,word=0,text='corrected',start=1.3,end=1.9)]
        rejects(lambda:apply_edits(copy.deepcopy(data),[dict(segment=0,word=3,text='bad',start=1,end=2)],1,5))
        assert manual_highlight(copy.deepcopy(data),dict(start=1,end=5,caption_edits=edits))['transcript']=='corrected example text'
        # Real branded output and music; all assets generated from fixtures.
        brand=jobs.assets/'brands'/'test.json'; write_json(brand,{'name':'Pro test','cta':'Subscribe','duration':1,'theme':'plum','animation':'zoom'})
        music=jobs.assets/'music'/'test.wav'; subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','lavfi','-i','sine=frequency=220','-t','1',str(music)],check=True,timeout=30)
        app=Dashboard(p,config,allow_control=True); server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(app)); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start(); base=f'http://127.0.0.1:{server.server_port}'
        def get(path): return urllib.request.urlopen(base+path,timeout=15)
        def post(path,raw,code=200):
            body=json.dumps(raw).encode(); req=urllib.request.Request(base+path,data=body,headers={'Content-Type':'application/json'})
            try:
                with urllib.request.urlopen(req,timeout=30) as r:
                    assert r.status==code; return json.loads(r.read())
            except urllib.error.HTTPError as e:
                assert e.code==code,(e.code,e.read()); return json.loads(e.read())
        try:
            assert 'New manual clip' in get('/studio').read().decode()
            assert 'Render revision' in get(f'/studio-editor?job={parent}&clip=-1').read().decode()
            assert len(json.load(get(f'/studio-editor-words?job={parent}&start=1&end=5')))==3
            with get(f'/studio-job-source?job={parent}') as response:
                assert response.headers['Content-Type']=='video/mp4'; response.read()
            assert get('/studio-editor.js').read(); assert get('/studio-job-tools.js').read()
            if os.environ.get('CLIPFORGE_BROWSER_TEST')=='1':
                from playwright.sync_api import sync_playwright
                with sync_playwright() as playwright:
                    browser=playwright.chromium.launch(executable_path=os.environ.get('CLIPFORGE_CHROMIUM','/usr/bin/chromium'),headless=True,args=['--no-sandbox'])
                    page=browser.new_page(viewport={'width':1400,'height':900}); errors=[]
                    page.on('pageerror',lambda exc:errors.append(str(exc)))
                    page.goto(base+f'/studio-editor?job={parent}&clip=-1')
                    page.wait_for_function("document.querySelector('#caption-status').textContent.includes('4 words loaded.')",timeout=10000)
                    page.locator('[name=manual_start]').fill('1'); page.locator('[name=manual_end]').fill('5')
                    page.locator('#load-words').click(); page.wait_for_function("document.querySelector('#caption-status').textContent.includes('3 words loaded.')",timeout=10000)
                    page.locator('#words tr').first.locator('input').first.fill('browser correction')
                    page.locator('[name=instructions]').fill('yellow captions, center crop, font size 84, music volume 12%'); page.locator('#interpret').click()
                    assert page.locator('[name=layout]').input_value()=='center_crop'
                    assert page.locator('[name=font_size]').input_value()=='84'
                    assert page.locator('[name=music_volume]').input_value()=='0.12'
                    assert page.locator('#selected-range').evaluate('(x)=>x.style.width')=='50%'
                    page.locator('#source').evaluate('(v)=>v.currentTime=2')
                    page.wait_for_timeout(500)
                    assert not errors,errors
                    page.screenshot(path=str(p/'browser.png'))
                    page.goto(base+'/studio'); page.locator('#brand-form [name=name]').fill('Browser brand'); page.locator('#brand-form [name=theme]').select_option('plum'); assert page.locator('#brand-name').inner_text()=='Browser brand'; assert not errors,errors
                    browser.close()
                print('PASS: Chromium editor controls, timeline, caption corrections, instruction parser and brand draft')
            raw=dict(token=app.token,authorized='yes',parent=parent,manual_start=1,manual_end=5,caption_edits=edits,category='podcast',layout='blurred_background',captions='on',font_size=76,caption_position=65,brand=brand.name,music=music.name,music_volume=.1,queue='yes')
            post('/studio-edit-submit',dict(raw,token='bad'),400)
            post('/studio-edit-submit',dict(raw,manual_end=99),400)
            with patch.object(CreatorJobs,'launch_worker',return_value=FakeProcess()):
                jid=post('/studio-edit-submit',raw)['job']
            spec=read_json(jobs.job(jid)/'job.json'); assert spec['queue'] is False and spec['manual']['start']==1
            cwd=Path.cwd(); shim={}
            def forbidden(*a,**kw): raise AssertionError('Unexpected Whisper initialization')
            if importlib.util.find_spec('faster_whisper') is None: shim={'faster_whisper':SimpleNamespace(WhisperModel=forbidden)}
            try:
                os.chdir(p)
                # New manual jobs must skip automatic analysis completely.
                with patch.dict(sys.modules,shim),patch('pipeline.highlight_detection_v3.HighlightDetectorV3.detect',side_effect=AssertionError('Automatic scoring ran')): run_job(config,jid)
            finally: os.chdir(cwd)
            state=read_json(jobs.job(jid)/'state.json'); assert state['status']=='completed',state
            assert len(state['clips'])==1 and abs(state['clips'][0]['duration']-4)<.001
            assert 4.8<probe_duration(jobs.preview(jid,0))<5.3
            report=read_json(jobs.job(jid)/'metadata'/'input_v3_report.json'); assert report['version']==VERSION and report['selection_mode']=='manual' and report['publishing_queue']['added']==0
            assert (work/'transcripts'/'input.json').read_bytes()==oldbytes and config.read_bytes()==before
            assert 'corrected' in read_json(jobs.job(jid)/'transcripts'/'input.json')['segments'][0]['text']
            ass=Path(state['clips'][0]['subtitles']).read_text(encoding='utf-8'); assert 'CORRECTED' in ass.upper()
            with get(f'/studio-download?job={jid}&clip=0') as response:
                assert 'attachment' in response.headers['Content-Disposition']; assert response.read()==jobs.preview(jid,0).read_bytes()
            with get(f'/studio-download-all?job={jid}') as response:
                with zipfile.ZipFile(io.BytesIO(response.read())) as z: assert z.namelist()==['clip_01.mp4']
            # Parent deletion protected by child dependency. Cancel a queued local fixture before execution.
            post('/studio-job-delete',dict(token=app.token,authorized='yes',job=parent,confirm=parent),400)
            with patch.object(CreatorJobs,'launch_worker',return_value=FakeProcess()):
                cancel_id=post('/studio-edit-submit',raw)['job']
            post('/studio-job-cancel',dict(token=app.token,authorized='yes',job=cancel_id))
            try:
                os.chdir(p); run_job(config,cancel_id)
            finally: os.chdir(cwd)
            assert read_json(jobs.job(cancel_id)/'state.json')['status']=='cancelled'
            with patch.object(CreatorJobs,'launch_worker',return_value=FakeProcess()):
                retry_id=post('/studio-job-retry',dict(token=app.token,authorized='yes',job=cancel_id))['job']
            assert read_json(jobs.job(retry_id)/'job.json')['manual']==spec['manual']
            # Retry child is independent of cancelled job; clean up stopped fixture only.
            post('/studio-job-delete',dict(token=app.token,authorized='yes',job=cancel_id,confirm='wrong'),400)
            post('/studio-job-delete',dict(token=app.token,authorized='yes',job=cancel_id,confirm=cancel_id))
            assert not (jobs.base/cancel_id).exists()
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=5)
        print('PASS: real manual clip, corrected captions, cache reuse, music and branded zoom outro, safe HTTP routes, downloads, cancellation, retry and protected deletion')
        # Cache is content- and settings-keyed: test reuse and invalidation without repeating scoring.
        sample={'samples':[{'timestamp':0.,'normalized_motion':.5,'scene_change':False,'motion_spike':False}]}
        cache=p/'cache'/'features.json'; settings=dict(enabled=True,sample_interval=.5,_creator_cache=str(cache))
        detect_cfg=dict(cfg['highlights_v2']); detect_cfg.update(cfg.get('highlights_v3',{}))
        with patch('pipeline.highlight_detection_v2.HighlightDetectorV2.detect',return_value=[]),patch('pipeline.highlight_detection_v3.VisualAnalyzer.analyse',return_value=sample) as analyse:
            HighlightDetectorV3(detect_cfg,settings).detect(data,None,video)
            HighlightDetectorV3(detect_cfg,settings).detect(data,None,video)
            assert analyse.call_count==1
            HighlightDetectorV3(detect_cfg,dict(settings,sample_interval=2)).detect(data,None,video)
            assert analyse.call_count==2
        print('PASS: content/settings-keyed visual analysis cache reuse and invalidation')
        import logging; logging.shutdown()
    print('ALL CREATOR PRO OFFLINE CHECKS PASSED')

if __name__=='__main__': main()
