"""Offline v1.2 UI upgrade checks: persisted sources, navigation, status and real audio mix."""
import copy
import json
import tempfile
import subprocess
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.parse import urlencode
from unittest.mock import patch
import yaml
from pipeline.master_dashboard import Master
from pipeline.channel_profiles import create_profile
from pipeline.automation_ui import apply, page
from pipeline.dashboard_ux import worker_status
from pipeline.creator_settings import normalize
from pipeline.creator_jobs import CreatorJobs
from pipeline.intelligent_editing import render, digest
from test_v12 import fixture
ROOT=Path(__file__).resolve().parents[1]

def source(sid,letter,**kw):
    return dict(action='save_source',source_id=sid,source_name=sid.title(),source_channel='UC'+letter*22,source_category='podcast',layout='auto',reuse_authorized='yes',enabled='yes',max_clips='3',clip_min='30',clip_max='60',source_min='600',source_max='14400',check_interval='300',**kw)

def main():
    import socket
    base=yaml.safe_load((ROOT/'config.example.yaml').read_text())
    with tempfile.TemporaryDirectory() as td:
        root=Path(td); project=root/'project'; project.mkdir(); (project/'config.example.yaml').write_text(yaml.safe_dump(base))
        c=copy.deepcopy(base); c['youtube']['expected_channel_id']='UC'+'a'*22;c['publishing'].update(channel_id='default',database_path=str(project/'publish.db'),storage_directory=str(project/'store'),worker_lock=str(project/'pub.lock'));c['processing'].update(database_path=str(project/'process.db'),workspace_directory=str(project/'processing'));c['source_monitor'].update(database_path=str(project/'src.db'),sources_file=str(project/'sources.yaml'));c['orchestrator'].update(instance_lock=str(project/'orch.lock'),state_file=str(project/'state.json'),enabled=False);c['youtube']['token_path']=str(project/'creds'/'token.json');c['editing_v12']={'enabled':True,'pause_uploads':True,'niche':'gaming'}
        (project/'config.yaml').write_text(yaml.safe_dump(c));(project/'sources.yaml').write_text('version: 1\nsources: []\n');create_profile(project,'podcast','UC'+'b'*22,base)
        for port in range(18300,18400):
            sockets=[]
            try:
                for n in (port+1,port+2):
                    sock=socket.socket(); sockets.append(sock);sock.bind(('127.0.0.1',n))
                break
            except OSError: continue
            finally:
                for sock in sockets:sock.close()
        m=Master(project,port)
        try:
            app=m.apps['podcast']; url=f'http://127.0.0.1:{m.servers["podcast"].server_port}'
            def post(raw):
                return urlopen(Request(url+'/automation-setup',data=urlencode(dict(raw,token=app.token)).encode(),headers={'Content-Type':'application/x-www-form-urlencoded'}),timeout=15)
            with post(source('first','c',editing_source='')) as r:
                assert 'edit=first' in r.url and '#sources' in r.url
                body=r.read().decode(); assert 'value="first"' in body and 'Edit saved source' in body and 'Master Control' in body
            with post(source('second','d',editing_source='')) as r: assert 'edit=second' in r.url
            with post(dict(source('first','c',editing_source='first'),source_name='Updated first',source_max='18000')) as r:
                body=r.read().decode();assert 'Updated first' in body and 'value="18000"' in body
            saved=yaml.safe_load(Path(app.source['sources_file']).read_text())['sources']; assert [s['id'] for s in saved]==['first','second'] and saved[0]['name']=='Updated first' and saved[0]['max_duration_seconds']==18000
            assert yaml.safe_load((project/'sources.yaml').read_text())['sources']==[]
            with post(source('duplicate','c',editing_source='')) as r:
                assert 'draft=1' in r.url and 'already registered' in r.read().decode()
            with post(source('first','c',editing_source='')) as r: assert 'draft=1' in r.url
            assert len(yaml.safe_load(Path(app.source['sources_file']).read_text())['sources'])==2
            for route in ('/','/automation-setup','/studio'):
                with urlopen(url+route,timeout=15) as r: assert 'Master Control' in r.read().decode()
            assert m.status()['podcast']['state']=='disabled'
            app.orch['enabled']=True;assert worker_status(app)['state']=='stopped'
            state=Path(app.orch['state_file']);state.parent.mkdir(parents=True,exist_ok=True)
            state.write_text(json.dumps({'status':'running','pid':12345,'updated_at':datetime.now(timezone.utc).isoformat(),'services':{'processing_worker':{'status':'running'}}}))
            assert worker_status(app)['state']=='external'
            class Fake:
                pid=12345
                def poll(self):return None
            with patch.object(app,'child',Fake()): assert worker_status(app)['state']=='running'
            state.write_text(json.dumps({'status':'running','updated_at':(datetime.now(timezone.utc)-timedelta(minutes=10)).isoformat()}));assert worker_status(app)['state']=='stale'
            j=CreatorJobs(project,app.config_path); track=j.assets/'music'/'fixture.wav'
            subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','sine=frequency=880:duration=4',str(track)],check=True,timeout=30)
            with post({'action':'save_discovery','discover_livestreams':'yes'}) as r: assert '#sources' in r.url
            assert app.source['discover_livestreams'] is True and not m.apps['default'].source.get('discover_livestreams')
            with post({'action':'save_music','default_music':'fixture.wav','default_music_volume':'0.06'}) as r:assert '#music' in r.url
            assert app.config['editing_v12']['default_music']==str(track) and 'default_music' not in m.apps['default'].config['editing_v12']
            with post(dict(source('first','c',editing_source='first'),music='__off__')) as r: assert 'edit=first' in r.url
            assert normalize(app.config['creator_source_templates']['first'])['music_disabled']
            print('PASS: real HTTP source creation, edit, retention, validation draft, profile isolation, navigation, heartbeat states and music settings')
        finally:m.close()
        src=root/'sport.mp4';fixture(src); c=copy.deepcopy(base);c['video'].update(width=180,height=320,fps=5,encoder='libx264',cpu_preset='ultrafast');c['editing_v12']={'enabled':True,'default_music':str(track),'default_music_volume':.06}; c['_source_context']={'title':'Tennis IRL','url':'https://www.youtube.com/watch?v=abcdefghijk','category':'gaming','source_id':'fixture'}
        h=dict(rank=1,start=0,end=30,duration=30,score=.9,transcript='This tennis match was very exciting.'); words=[{'word':w,'start':i*.4,'end':i*.4+.35} for i,w in enumerate(h['transcript'].split())]; transcript={'duration':32,'segments':[{'start':0,'end':3,'text':h['transcript'],'words':words}]}
        r=render(c,src,transcript,h,root/'out'); ev=r['editing_evidence'];assert ev['music']['applied'] and ev['music']['gain']==.06 and ev['sha256']==digest(r['video']) and ev['passed'],ev
        assert abs(float(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','default=nw=1:nk=1',r['video']],text=True))-30)<.3
        print('PASS: real automatic FFmpeg music mix, retained duration, evidence digest after mix')
if __name__=='__main__': main()
