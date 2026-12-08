"""Offline v1.2 smoke/regression: real FFmpeg, database gates, master profile isolation."""
import copy
import json
import os
import socket
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path
from unittest.mock import patch
import yaml
from pipeline.intelligent_editing import classify,decide,render,eligible,evidence_path,review_evidence,contextual_title,adjust_highlights,digest,sample_quality
from pipeline.channel_profiles import create_profile
from pipeline.master_dashboard import Master,check_isolation,profile_configs
from pipeline.application_lock import ApplicationLock
from pipeline.playlist_assignment import assign,enqueue
from pipeline.publishing_queue import PublishingQueue
from pipeline.preview_media import probe
ROOT=Path(__file__).resolve().parents[1]


def fails(fn):
    try: fn()
    except (ValueError,RuntimeError,OSError): return
    raise AssertionError('Expected safety rejection')


def fixture(path,black=False):
    pattern='color=black:size=320x180:rate=5' if black else 'testsrc2=size=320x180:rate=5'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',pattern,'-f','lavfi','-i','sine=frequency=440','-t','32','-c:v','libx264','-threads','2','-preset','ultrafast','-c:a','aac',str(path)],check=True,timeout=60)


def test_editing(root,base):
    assert classify('Speed plays tennis IRL','', 'gaming')['category']=='sports'
    assert classify('Speed plays FIFA football gameplay','', 'gaming')['category']=='gaming'
    assert classify('IRL gaming vlog','', 'gaming')['confidence']=='low'
    assert classify('Random stream','', 'gaming')['category']=='general'
    assert classify('Podcast episode with Jane','', 'podcast')['category']=='podcast'
    src=root/'sports.mp4'; fixture(src); blank=root/'blank.mp4';fixture(blank,True)
    assert sample_quality(src,0,30)['pass'] and not sample_quality(blank,0,30)['pass']
    from PIL import Image
    wm=root/'watermark.png';Image.new('RGBA',(40,40),(240,20,250,255)).save(wm)
    c=copy.deepcopy(base);c['video'].update(width=180,height=320,fps=5,encoder='libx264',cpu_preset='ultrafast');c['publishing']['channel_id']='default';c['editing_v12']={'enabled':True,'pause_uploads':False,'niche':'gaming','watermark':str(wm)};c['_source_context']={'title':'Speed plays tennis IRL','url':'https://www.youtube.com/watch?v=abcdefghijk','category':'gaming','source_id':'fixture'}
    h=dict(rank=1,start=0,end=30,duration=30,score=.9,transcript='This tennis match was very exciting.')
    assert decide(c,src,h)['layout']=='blurred_background'
    c['_source_context']['title']='Minecraft gameplay'; assert decide(c,src,h)['layout']=='blurred_background' # conflicting transcript / no verified region
    c['_source_context']['title']='Speed plays tennis IRL'
    words=[{'word':w,'start':i*.4,'end':i*.4+.35} for i,w in enumerate(h['transcript'].split())]; transcript={'duration':32,'segments':[{'start':0,'end':3,'text':h['transcript'],'words':words}]}
    r=render(c,src,transcript,h,root/'output'); assert r['layout']=='blurred_background',r
    assert r['editing_evidence']['passed'],r['editing_evidence']; assert r['editing_evidence']['decision']['classification']['category']=='sports'
    video=Path(r['video']); info=probe(video); v=next(s for s in info['streams'] if s['codec_type']=='video');assert (v['width'],v['height'])==(180,320)
    q=PublishingQueue(root/'pub.db');item=dict(video_path=str(video),clip_id='fixture',title='Tennis',source_url=c['_source_context']['url'],duration=30); assert q.add_clip(item); clip=q.get_clips()[0]
    assert eligible(c,clip);assert not eligible(dict(c,editing_v12=dict(c['editing_v12'],pause_uploads=True)),clip)
    assert not eligible(c,dict(clip,channel_id='podcast')); assert not eligible(c,dict(clip,video_hash='x'*64)); assert not eligible(c,dict(clip,video_path=str(src)))
    ev=evidence_path(video); e=json.loads(ev.read_text());e['passed']=False;e['decision']['review_reasons']=['manual review configured'];ev.write_text(json.dumps(e));assert not eligible(c,clip);assert review_evidence(c,clip) and eligible(c,clip)
    e['decision']['review_reasons']=['watermark rendering failed'];ev.write_text(json.dumps(e));fails(lambda:review_evidence(c,clip))
    t=contextual_title('Speed plays tennis IRL','Can I do a ten second interview?','sports');assert 'tennis' in t and 'interview?' not in t
    highlights=adjust_highlights([dict(h,start=.5,end=30.5)],{'segments':[{'start':0,'end':31,'words':[]}]},30,60);assert highlights[0]['start']==0 and highlights[0]['end']==31
    print('PASS: source/clip classification, no fake facecam, real vertical render + watermark, blank rejection, hash-bound review and legacy gate')


def test_master(root,base):
    project=root/'project';project.mkdir();(project/'config.example.yaml').write_text(yaml.safe_dump(base))
    c=copy.deepcopy(base);c['youtube']['expected_channel_id']='UC'+'a'*22;c['publishing'].update(channel_id='default',database_path=str(project/'publish.db'),storage_directory=str(project/'store'),worker_lock=str(project/'pub.lock'));c['processing'].update(database_path=str(project/'process.db'),workspace_directory=str(project/'processing'));c['source_monitor'].update(database_path=str(project/'src.db'),sources_file=str(project/'sources.yaml'));c['orchestrator'].update(instance_lock=str(project/'orch.lock'),state_file=str(project/'state.json'));c['youtube']['token_path']=str(project/'creds'/'token.json');c['editing_v12']={'enabled':True,'pause_uploads':True,'niche':'gaming'}
    (project/'config.yaml').write_text(yaml.safe_dump(c));(project/'sources.yaml').write_text('version: 1\nsources: []\n')
    a=create_profile(project,'podcast','UC'+'b'*22,base);assert check_isolation(profile_configs(project));fails(lambda:create_profile(project,'other','UC'+'b'*22,base));p=yaml.safe_load(a.read_text());assert p['editing_v12']['pause_uploads'] and not p['publishing']['auto_upload'] and not p['lifecycle']['schedule']
    # Find a pair of available adjacent loopback ports; master uses +1 and +2.
    for port in range(18000,18200):
        ss=[]
        try:
            for n in (port+1,port+2): s=socket.socket();s.bind(('127.0.0.1',n));ss.append(s)
            break
        except OSError: continue
        finally:
            for s in ss:s.close()
    m=Master(project,port)
    try:
        assert 'podcast' in m.page() and 'PAUSED' in m.page()
        for name,server in m.servers.items():
            with urllib.request.urlopen(f'http://127.0.0.1:{server.server_port}/api/status',timeout=10) as r: assert json.load(r)['channel']==name
        fails(lambda:m.action({'action':'resume','profile':'default'}))
        m.action({'action':'resume','profile':'default','confirm':'yes'}); assert not m.apps['default'].config['editing_v12']['pause_uploads'];assert m.apps['podcast'].config['editing_v12']['pause_uploads']
        m.action({'action':'pause','profile':'default'});assert m.apps['default'].config['editing_v12']['pause_uploads']
    finally:m.close()
    lock=ApplicationLock(root/'shared.lock');other=ApplicationLock(root/'shared.lock');assert lock.acquire() and not other.acquire();lock.release();assert other.acquire();other.release()
    print('PASS: two real loopback dashboards, isolation, explicit resume, independent pause, shared lock contention')


class Request:
    def __init__(self,result): self.result=result
    def execute(self): return self.result
class FakeAPI:
    def __init__(self): self.present=False;self.inserts=0;self.owner='UC'+'a'*22
    def playlists(self): return self
    def videos(self): return self
    def playlistItems(self): return self
    def list(self,**kw): return Request({'items':[{'snippet':{'channelId':self.owner}}] if 'id' in kw else ([{'id':'existing'}] if self.present else [])})
    def insert(self,**kw):self.present=True;self.inserts+=1;return Request({})

def test_playlists():
    api=FakeAPI();assert assign(api,api.owner,'PLabcdefghijk','abcdefghijk')=='added';assert assign(api,api.owner,'PLabcdefghijk','abcdefghijk')=='already_present';assert api.inserts==1;fails(lambda:assign(api,'UC'+'b'*22,'PLabcdefghijk','abcdefghijk'));print('PASS: mocked playlist ownership and idempotent insertion')

if __name__=='__main__':
    base=yaml.safe_load((ROOT/'config.example.yaml').read_text())
    with tempfile.TemporaryDirectory() as td:
        root=Path(td);test_editing(root,base);test_master(root,base);test_playlists()
    print('ALL V1.2 OFFLINE CHECKS PASSED')
