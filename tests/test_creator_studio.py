"""Offline Creator Studio regression. No network, OAuth, model download or real uploads."""
import copy
import json
import os
import sys
import importlib.util
from types import SimpleNamespace
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer
import yaml
from pipeline.creator_settings import normalize,apply_settings
from pipeline.creative_editor import CreativeVideoEditor,layout_for,finish,probe_duration,has_audio
from pipeline.creator_brand import build_outro
from pipeline.creator_jobs import CreatorJobs,youtube_url,read_json,run_job
from pipeline.dashboard import Dashboard,make_handler

ROOT=Path(__file__).resolve().parents[1]

def rejects(fn):
    try: fn()
    except (ValueError,RuntimeError): return
    raise AssertionError('Expected rejection')

def ffmpeg(*args): subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-nostdin','-y',*map(str,args)],check=True,timeout=120)

def main():
    s=normalize({'instructions':'Find 3 funny clips under 40 seconds, facecam above gameplay, yellow captions.'})
    assert (s['category'],s['layout'],s['max_clips'],s['max_duration'],s['objective'])==('gaming','gaming_split',3,40,'funny')
    assert normalize({'category':'podcast'})['layout']=='blurred_background'
    assert normalize({'category':'vlog'})['layout']=='smart_crop'
    assert normalize({'instructions':'funny 5 clips','max_clips':'2'})['max_clips']==2
    rejects(lambda:normalize({'category':'gaming','facecam':'0.9,0,0.5,0.4'}))
    rejects(lambda:normalize({'max_clips':99})); rejects(lambda:youtube_url('https://evil.example/watch?v=ABCDEFGHIJK'))
    assert youtube_url('https://youtu.be/ABCDEFGHIJK?t=3')=='https://www.youtube.com/watch?v=ABCDEFGHIJK'
    print('PASS: category/layout selection, instructions, explicit overrides and URL/region validation')
    with tempfile.TemporaryDirectory() as temp:
        p=Path(temp); cfg=yaml.safe_load((ROOT/'config.example.yaml').read_text(encoding='utf-8'))
        cfg['video'].update(width=180,height=320,fps=10,encoder='libx264',fallback_encoder='libx264')
        cfg['quality']['min_highlight_score']=0.0; cfg['highlights_v2']['min_score']=0.0; cfg['visual_analysis']['enabled']=False
        cfg['publishing'].update(database_path=str(p/'publish.db'),worker_lock=str(p/'publish.lock'),storage_directory=str(p/'store'),auto_upload=False)
        cfg['processing'].update(database_path=str(p/'process.db'),workspace_directory=str(p/'processing'))
        cfg['source_monitor']['database_path']=str(p/'sources.db'); cfg['orchestrator'].update(instance_lock=str(p/'orchestrator.lock'),state_file=str(p/'state.json'))
        cfg['paths']['raw']=str(p/'raw'); cfg['pipeline']['paths']['clips']=str(p/'clips'); (p/'raw').mkdir()
        config=p/'config.yaml'; config.write_text(yaml.safe_dump(cfg),encoding='utf-8'); before=config.read_bytes()
        source=p/'raw'/'gaming.mp4'; music=p/'music.wav'; outro=p/'outro.mp4'; mixed=p/'mixed.mp4'
        ffmpeg('-f','lavfi','-i','testsrc2=size=320x180:rate=10','-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t','3','-c:v','libx264','-c:a','aac',source)
        ffmpeg('-f','lavfi','-i','sine=frequency=220:sample_rate=48000','-t','1',music)
        ffmpeg('-f','lavfi','-i','color=c=blue:s=320x180:r=10','-t','1','-c:v','libx264',outro)
        for mode in ('gaming_split','center_crop'):
            result=p/(mode+'.mp4'); f=layout_for(mode,180,320,(.02,.02,.28,.28))
            ffmpeg('-i',source,'-filter_complex_threads','2','-filter_complex',f,'-map','[vertical]','-map','0:a','-c:v','libx264','-c:a','aac',result)
            assert result.stat().st_size>0
        brand=p/'brand.json'; brand.write_text(json.dumps({'name':'Test channel','cta':'Subscribe','duration':1}),encoding='utf-8')
        generated=build_outro(brand,p,cfg['video']); assert 0.9<=probe_duration(generated)<=1.2
        finish(p/'gaming_split.mp4',mixed,{'music':str(music),'music_volume':.1,'outro':str(generated)},cfg['video'])
        assert 3.8<=probe_duration(mixed)<=4.3 and has_audio(mixed)
        # Use actual editor, no captions; fixture with audio and an empty transcript.
        c=copy.deepcopy(cfg); settings=normalize({'category':'gaming','captions':'off','min_duration':5,'max_duration':10}); apply_settings(c,settings)
        command=CreativeVideoEditor(c).build_command(source,0,3,'captions.ass',p/'no_captions.mp4','libx264')
        assert 'ass=' not in command[command.index('-filter_complex')+1]
        subprocess.run(command,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=120)
        assert (p/'no_captions.mp4').stat().st_size>0
        print('PASS: real split-screen and center-crop rendering, music ducking, generated brand outro, concatenation, captions off')
        jobs=CreatorJobs(p,config)
        rejects(lambda:jobs.submit({'source_type':'local','local':'gaming.mp4'}))
        rejects(lambda:jobs.submit({'source_type':'local','local':'../outro.mp4','authorized':'yes'}))
        class Process:
            def poll(self): return None
        with patch('pipeline.creator_jobs.subprocess.Popen',return_value=Process()):
            jid=jobs.submit({'source_type':'local','local':'gaming.mp4','authorized':'yes','category':'gaming'})
        work=jobs.job(jid); assert (work/'input.mp4').read_bytes()==source.read_bytes()
        assert read_json(work/'job.json')['queue'] is False
        assert config.read_bytes()==before
        # This mocked worker never runs; explicitly release its fixture state.
        from pipeline.creator_jobs import write_json
        write_json(work/'state.json',{'status':'cancelled','clips':[]})
        jobs.processes.pop(jid,None)
        print('PASS: isolated job creation, input snapshot, explicit authorization, unchanged configuration')
        # Actual worker and pipeline path with a cached synthetic transcript, avoiding any model/API calls.
        long_video=p/'raw'/'podcast_fixture.mp4'
        ffmpeg('-f','lavfi','-i','testsrc2=size=320x180:rate=10','-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t','8','-c:v','libx264','-c:a','aac',long_video)
        with patch('pipeline.creator_jobs.subprocess.Popen',return_value=Process()):
            real_id=jobs.submit({'source_type':'local','local':long_video.name,'authorized':'yes','category':'podcast','min_duration':'5','max_duration':'8','max_clips':'1','queue':'yes'})
        real_work=jobs.job(real_id); (real_work/'transcripts').mkdir()
        words='imagine your life can change because you believe in your goal today'.split()
        transcript={'language':'en','duration':8.0,'segments':[{'start':0.,'end':8.,'text':' '.join(words),'words':[{'word':w,'start':i*.6,'end':i*.6+.5,'probability':.99} for i,w in enumerate(words)]}]}
        (real_work/'transcripts'/'input.json').write_text(json.dumps(transcript),encoding='utf-8')
        cwd=Path.cwd()
        # On minimal build hosts, only satisfy the lazy import; cached transcript must prevent inference.
        def forbidden(*args,**kwargs): raise AssertionError('Unexpected Whisper initialization')
        shim={} if importlib.util.find_spec('faster_whisper') else {'faster_whisper':SimpleNamespace(WhisperModel=forbidden)}
        try:
            os.chdir(p)
            with patch.dict(sys.modules,shim): run_job(config,real_id)
        finally: os.chdir(cwd)
        real=read_json(real_work/'state.json'); assert real['status']=='completed' and len(real['clips'])==1,real
        assert jobs.preview(real_id,0).is_file() and real['queue']['added']==1
        from pipeline.publishing_queue import PublishingQueue
        q=PublishingQueue(cfg['publishing']['database_path']); assert q.get_clips()[0]['status']=='pending_review'
        with patch('pipeline.creator_jobs.subprocess.Popen',return_value=Process()):
            regenerated=jobs.submit({'source_type':'regenerate','parent':real_id,'authorized':'yes','category':'gaming'})
        assert (jobs.job(regenerated)/'transcripts'/'input.json').read_bytes()==(real_work/'transcripts'/'input.json').read_bytes()
        print('PASS: actual creator worker, cached transcript, V3 pipeline, pending review registration and regeneration cache')
        app=Dashboard(p,config,allow_control=True); server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(app)); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        base=f'http://127.0.0.1:{server.server_port}'
        try:
            assert 'Custom Clipping Studio' in urllib.request.urlopen(base+'/').read().decode()
            page=urllib.request.urlopen(base+'/studio').read().decode(); assert 'Generate clips' in page and 'Brand kits' in page
            boundary='CreatorTestBoundary'
            def post(token):
                fields={'token':token,'authorized':'yes','name':'Example','duration':'2','cta':'Subscribe'}
                body=''.join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k,v in fields.items())+f'--{boundary}--\r\n'
                request=urllib.request.Request(base+'/studio-brand',data=body.encode(),headers={'Content-Type':'multipart/form-data; boundary='+boundary})
                return urllib.request.urlopen(request).read().decode()
            assert 'Invalid confirmation token' in post('wrong')
            assert 'Brand kit saved' in post(app.token)
            assert len(list(jobs.assets.joinpath('brands').glob('*.json')))==1
            fields={'token':app.token,'authorized':'yes','source_type':'upload','category':'gaming','max_clips':'1'}
            head=''.join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k,v in fields.items()).encode()
            head+=f'--{boundary}\r\nContent-Disposition: form-data; name="video"; filename="browser.mp4"\r\nContent-Type: video/mp4\r\n\r\n'.encode()
            body=head+source.read_bytes()+f'\r\n--{boundary}--\r\n'.encode()
            request=urllib.request.Request(base+'/studio-submit',data=body,headers={'Content-Type':'multipart/form-data; boundary='+boundary})
            with patch('pipeline.creator_jobs.subprocess.Popen',return_value=Process()):
                response=urllib.request.urlopen(request).read().decode()
            assert 'Job submitted' in response
            browser_jobs=[x for x in jobs.list() if x['name']=='browser.mp4']; assert len(browser_jobs)==1
            assert (jobs.job(browser_jobs[0]['id'])/'input.mp4').read_bytes()==source.read_bytes()

        finally: server.shutdown(); server.server_close(); thread.join(timeout=5)
        assert config.read_bytes()==before
        print('PASS: dashboard navigation, real loopback studio route, CSRF rejection, persistent brand kit and browser file upload')
        import logging
        logging.shutdown()
    print('ALL CREATOR STUDIO OFFLINE CHECKS PASSED')

if __name__=='__main__': main()
