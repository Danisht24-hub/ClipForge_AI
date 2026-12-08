"""Offline automation policy and real HTTP/FFmpeg browser-compatible media checks."""
import json
import subprocess
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer
import yaml
from pipeline.automation_policy import enforce,limits,valid_highlight,verify_media
from pipeline.automation_ui import build_config,source_entry,apply
from pipeline.creator_jobs import CreatorJobs,write_json
from pipeline.dashboard import Dashboard,make_handler
from pipeline.preview_media import probe

ROOT=Path(__file__).resolve().parents[1]
DEST='UC'+'a'*22; SRC='UC'+'b'*22


def rejects(fn):
    try: fn()
    except (ValueError,RuntimeError): return
    raise AssertionError('Expected validation failure')


def codec(path):
    return next(s['codec_name'] for s in probe(path)['streams'] if s['codec_type']=='video')


def main():
    d={'creator_source_templates':{'source':{'min_duration':5,'max_duration':60}},'quality':{'min_clip_duration':5}}
    assert enforce(d,'source')==(30,60)
    assert d['quality']['min_clip_duration']==30 and d['highlights_v2']['candidate_durations']==[30,45,60]
    assert not valid_highlight({'start':1,'end':30.99},30,60)
    assert valid_highlight({'start':1,'end':31},30,60)
    assert not valid_highlight({'start':float('nan'),'end':31},30,60)
    rejects(lambda:limits({'automation_policy':{'min_duration':30,'max_duration':29}}))
    channel={'channel_id':DEST,'channel_name':'Test channel','mode':'review','language':'en','daily':'3','interval':'4'}
    c=build_config({},channel,None); assert not c['publishing']['auto_upload'] and c['youtube']['expected_channel_id']==DEST
    rejects(lambda:build_config({},dict(channel,mode='automatic_private',confirm_upload='yes'),None))
    assert build_config(c,dict(channel,mode='automatic_private',confirm_upload='yes'),DEST)['publishing']['auto_upload']
    rejects(lambda:build_config(c,dict(channel,channel_id=SRC),DEST))
    raw=dict(source_id='test',source_name='Authorized fixture',source_channel=SRC,source_category='gaming',enabled='yes',reuse_authorized='yes',clip_min='30',clip_max='60')
    rejects(lambda:source_entry(dict(raw,reuse_authorized='no')))
    rejects(lambda:source_entry(dict(raw,clip_min='29')))
    assert source_entry(raw)[1]['min_duration']==30
    print('PASS: backend floor, source templates, ownership, OAuth and explicit upload gates')
    with tempfile.TemporaryDirectory() as tmp:
        p=Path(tmp); cfg=yaml.safe_load((ROOT/'config.example.yaml').read_text(encoding='utf-8'))
        cfg['publishing'].update(database_path=str(p/'publish.db'),worker_lock=str(p/'publish.lock'),storage_directory=str(p/'store'),auto_upload=False)
        cfg['processing'].update(database_path=str(p/'process.db'),workspace_directory=str(p/'processing'))
        cfg['source_monitor'].update(database_path=str(p/'sources.db'),sources_file=str(p/'sources.yaml'))
        cfg['orchestrator'].update(instance_lock=str(p/'orchestrator.lock'),state_file=str(p/'orchestrator.json'),enabled=False)
        cfg['paths']['raw']=str(p/'raw'); cfg['pipeline']['paths']['clips']=str(p/'clips'); (p/'raw').mkdir()
        cfg['youtube']['expected_channel_id']=None
        config=p/'config.yaml'; config.write_text(yaml.safe_dump(cfg),encoding='utf-8'); (p/'sources.yaml').write_text('version: 1\nsources: []\n',encoding='utf-8')
        # AV1 input reproduced from the user's source codec; H.264 proxy required even in an MP4 container.
        source=p/'raw'/'fixture av1.mp4'
        cmd=['ffmpeg','-hide_banner','-loglevel','error','-y','-f','lavfi','-i','testsrc2=size=320x180:rate=5','-f','lavfi','-i','sine=frequency=440','-t','2','-c:v','libaom-av1','-cpu-used','8','-threads','2','-c:a','aac',str(source)]
        subprocess.run(cmd,check=True,timeout=60); assert codec(source)=='av1'
        rejects(lambda:verify_media(source))
        good=p/'raw'/'thirty.mp4'
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','lavfi','-i','color=size=1080x1920:rate=1','-f','lavfi','-i','sine=frequency=220','-t','30','-c:v','libx264','-threads','2','-preset','ultrafast','-c:a','aac',str(good)],check=True,timeout=60)
        assert verify_media(good,vertical=True)>=30
        app=Dashboard(p,config,allow_control=True)
        assert 'Channel &amp; automation setup' in app.page()
        apply(app,dict(channel,action='save_channel')); assert not app.orch['enabled']
        rejects(lambda:apply(app,dict(action='enable_workflow',confirm_start='yes')))
        app.verified_channel=DEST
        apply(app,dict(raw,action='save_source'))
        assert yaml.safe_load((p/'sources.yaml').read_text())['sources'][0]['reuse_authorized'] is True
        apply(app,dict(action='enable_workflow',confirm_start='yes'))
        assert app.orch['enabled'] and app.proc['auto_process'] and not app.pub['auto_upload']
        apply(app,dict(action='emergency_stop'))
        assert not app.orch['enabled'] and not app.proc['auto_process'] and not app.pub['auto_upload']
        lifecycle=dict(action='save_lifecycle',protect='yes',cleanup='yes',confirm_cleanup='yes',schedule='yes',confirm_schedule='yes')
        rejects(lambda:apply(app,lifecycle))  # review mode cannot schedule public releases
        apply(app,dict(channel,action='save_channel',mode='automatic_public',confirm_upload='yes',confirm_public='yes'))
        rejects(lambda:apply(app,dict(lifecycle,confirm_cleanup='no')))
        rejects(lambda:apply(app,dict(lifecycle,confirm_schedule='no')))
        apply(app,lifecycle)
        from pipeline.lifecycle import schedule_enabled
        assert schedule_enabled(app.config) and app.config['lifecycle']['cleanup']
        assert app.config['pipeline']['version']=='1.2.0-alpha'
        assert app.config['lifecycle']['scheduled_uploads_per_day']==10
        assert app.config['lifecycle']['scheduled_upload_interval_minutes']==5
        apply(app,dict(action='emergency_stop'))
        assert not schedule_enabled(app.config)
        jobs=app.studio().jobs
        class Fake:
            def poll(self): return None
        with patch.object(CreatorJobs,'launch_worker',return_value=Fake()):
            jid=jobs.submit({'source_type':'local','local':source.name,'authorized':'yes','category':'gaming'})
        work=jobs.job(jid); (work/'transcripts').mkdir(); write_json(work/'transcripts'/'input.json',{'duration':2.0,'segments':[]}); write_json(work/'state.json',{'status':'completed','clips':[]})
        server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(app)); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start(); base=f'http://127.0.0.1:{server.server_port}'
        def get(url,headers=None): return urllib.request.urlopen(urllib.request.Request(base+url,headers=headers or {}),timeout=90)
        def download(url,name):
            with get(url) as r:
                assert r.headers['Content-Type']=='video/mp4'
                target=p/name; target.write_bytes(r.read()); assert codec(target)=='h264'; return target
        try:
            setup=get('/automation-setup').read(); assert b'Publishing destination' in setup and b'Storage &amp; scheduled publication' in setup
            name=urllib.parse.quote(source.name)
            url='/studio-input-preview?name='+name
            download(url,'local-proxy.mp4')
            with get(url,{'Range':'bytes=0-99'}) as r: assert r.status==206 and len(r.read())==100 and r.headers['Content-Range'].startswith('bytes 0-99/')
            download('/studio-job-source?job='+jid,'editor-proxy.mp4')
            assert b'Preparing source preview' in get('/studio-editor?job='+jid+'&clip=-1').read()
            assert b'studio-upload-preview' in get('/studio-tools.js').read()
            # Server-side upload fallback; only a valid token and explicit rights may create a proxy.
            headers={'X-ClipForge-Token':app.token,'X-ClipForge-Rights':'yes','X-ClipForge-Extension':'.mp4'}
            req=urllib.request.Request(base+'/studio-upload-preview',data=source.read_bytes(),headers=headers)
            with urllib.request.urlopen(req,timeout=90) as r: key=json.load(r)['name']
            download('/studio-upload-preview-file?name='+key,'uploaded-proxy.mp4')
            try: get('/studio-input-preview?name=../config.yaml')
            except urllib.error.HTTPError as exc: assert exc.code==404
            else: raise AssertionError('Path traversal was accepted')
            bad=urllib.request.Request(base+'/studio-upload-preview',data=source.read_bytes(),headers=dict(headers,**{'X-ClipForge-Token':'bad'}))
            try: urllib.request.urlopen(bad,timeout=10)
            except urllib.error.HTTPError as exc: assert exc.code==400
            else: raise AssertionError('Missing CSRF protection')
            assert codec(source)=='av1'  # originals unchanged
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=5)
        print('PASS: real AV1 → H.264 proxies for local input, editor, uploaded input, byte ranges and route scope')
        print('PASS: channel setup, authorized source, workflow enable and emergency stop with no network calls')
    print('ALL AUTOMATION & PREVIEW OFFLINE CHECKS PASSED')

if __name__=='__main__': main()
