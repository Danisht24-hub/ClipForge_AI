"""Offline test for built-in original music, integrated watermark and status cards."""
import copy
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen,Request
from datetime import datetime,timedelta,timezone
from contextlib import closing
import sqlite3
import yaml
from PIL import Image
from pipeline.music_library import seed,select,catalog,digest
from pipeline.intelligent_editing import render,classify
from pipeline.master_dashboard import Master
from pipeline.channel_profiles import create_profile
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.creator_jobs import CreatorJobs
from test_v12 import fixture
ROOT=Path(__file__).resolve().parents[1]


def main():
    rows=catalog();assert len(rows)==6 and len({r['mood'] for r in rows})==3
    for row in rows: assert digest(ROOT/'assets/music_builtin'/row['file'])==row['sha256']
    with tempfile.TemporaryDirectory() as td:
        root=Path(td);base=yaml.safe_load((ROOT/'config.example.yaml').read_text());project=root/'project';project.mkdir()
        shutil.copytree(ROOT/'assets/music_builtin',project/'assets/music_builtin');(project/'config.example.yaml').write_text(yaml.safe_dump(base));c=copy.deepcopy(base)
        c['youtube']['expected_channel_id']='UC'+'a'*22;c['publishing'].update(channel_id='default',database_path=str(project/'publish.db'),storage_directory=str(project/'store'),worker_lock=str(project/'pub.lock'));c['processing'].update(database_path=str(project/'process.db'),workspace_directory=str(project/'processing'));c['source_monitor'].update(database_path=str(project/'src.db'),sources_file=str(project/'sources.yaml'));c['orchestrator'].update(instance_lock=str(project/'orch.lock'),state_file=str(project/'state.json'),enabled=False);c['youtube']['token_path']=str(project/'creds'/'token.json');c['editing_v12']={'enabled':True,'pause_uploads':True,'niche':'gaming'}
        (project/'config.yaml').write_text(yaml.safe_dump(c));(project/'sources.yaml').write_text('version: 1\nsources: []\n');create_profile(project,'podcast','UC'+'b'*22,base)
        j=CreatorJobs(project,project/'config.yaml');assert len(j.choices(j.assets/'music',{'.mp3'}))==6;assert seed(project,j.assets/'music')==0
        own=j.assets/'music'/'my_track.mp3';own.write_bytes(b'unchanged');assert seed(project,j.assets/'music')==0 and own.read_bytes()==b'unchanged'
        cfg={'editing_v12':{'default_music':'__auto__','default_music_volume':.05},'publishing':{'channel_id':'podcast'},'_source_context':{'url':'fixture'}}
        dec={'classification':{'category':'podcast'}};choices={Path(select(cfg,{},dec,{'start':i,'rank':i},root=project)[0]).name for i in range(20)};assert len(choices)==2
        assert select(cfg,{'music_disabled':True},dec,{},root=project)[0] is None
        assert classify('Football podcast episode','', 'podcast')['category']=='podcast' and classify('राज का पॉडकास्ट','', 'podcast')['category']=='podcast'
        # Bind available ports without relying on real YouTube.
        import socket
        for port in range(18410,18500):
            sockets=[]
            try:
                for n in (port+1,port+2): sock=socket.socket();sockets.append(sock);sock.bind(('127.0.0.1',n))
                break
            except OSError:continue
            finally:
                for sock in sockets:sock.close()
        m=Master(project,port)
        try:
            app=m.apps['podcast'];url=f'http://127.0.0.1:{m.servers["podcast"].server_port}'
            with urlopen(url+'/automation-setup',timeout=10) as r: body=r.read().decode();assert 'Automatic · original instrumental rotation' in body and 'Quiet Orbit' in body and 'cf-music-grid' in body
            with urlopen(url+'/studio-editor-music?name='+rows[0]['file'],timeout=10) as r:assert r.headers['Content-Type'].startswith('audio/') and len(r.read())>1000
            with urlopen(Request(url+'/automation-setup',data=urlencode({'action':'save_music','default_music':'__auto__','default_music_volume':'.05','token':app.token}).encode()),timeout=10) as r:assert '#music' in r.url
            assert app.config['editing_v12']['default_music']=='__auto__' and 'default_music' not in m.apps['default'].config['editing_v12']
            UploadRecoveryManager(app.queue.database_path)
            with closing(sqlite3.connect(app.queue.database_path)) as con,con:
                now=datetime.now(timezone.utc).isoformat();future=(datetime.now(timezone.utc)+timedelta(hours=12)).isoformat();con.execute('INSERT INTO upload_recovery(queue_id,state,created_at,updated_at,destination_channel_id,publish_at,schedule_confirmed) VALUES(?,?,?,?,?,?,?)',(1,'completed',now,now,'UC'+'b'*22,future,1))
            st=m.status();assert st['podcast']['upcoming'][0]['kind']=='confirmed' and not st['default']['upcoming'];assert 'cf-master-grid' in m.page() and 'Publishing calendar' in m.page();assert 'session_uri' not in json.dumps(st)
        finally:m.close()
        src=root/'sports.mp4';fixture(src);wm=root/'wm.png';Image.new('RGBA',(40,40),(255,10,220,255)).save(wm)
        c=copy.deepcopy(base);c['video'].update(width=180,height=320,fps=5,encoder='libx264',cpu_preset='ultrafast');c['editing_v12']={'enabled':True,'niche':'gaming','watermark':str(wm),'default_music':'__auto__','default_music_volume':.07};c['_source_context']={'title':'Tennis IRL','url':'https://www.youtube.com/watch?v=abcdefghijk','category':'gaming','source_id':'fixture'}
        h=dict(rank=1,start=0,end=30,duration=30,score=.9,transcript='This tennis match was very exciting.');words=[{'word':w,'start':i*.4,'end':i*.4+.35} for i,w in enumerate(h['transcript'].split())];transcript={'duration':32,'segments':[{'start':0,'end':3,'text':h['transcript'],'words':words}]}
        # Old separate watermark function must not be called; new result retains audio, digest and branding.
        from unittest.mock import patch
        with patch('pipeline.intelligent_editing.watermark',side_effect=AssertionError('Unexpected extra encode')):
            result=render(c,src,transcript,h,root/'output')
        ev=result['editing_evidence'];assert ev['passed'] and ev['music']['applied'] and ev['music']['provenance']['origin'].startswith('Original') and ev['sha256']==digest(result['video']),ev
        # Visual watermark presence: sample pixel inside overlay, avoiding underlying foreground.
        import cv2
        cap=cv2.VideoCapture(result['video']);ok,frame=cap.read();cap.release();assert ok and frame[13,13,2]>frame[13,13,1]+35,frame[13,13]
        print('PASS: six verified originals, profile-isolated libraries, rotation, opt-out, preview, calendar, theme, Hindi title classification, actual single-pass branding and music mix')
if __name__=='__main__':main()
