"""Offline regression for saved-token restoration, account isolation and master details."""
import copy
import json
import os
import socket
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen
import yaml
from pipeline.master_dashboard import Master
from pipeline.channel_profiles import create_profile
from pipeline.channel_connection import connection_status, start_verification, verified_destination
from pipeline.channel_details import details

ROOT=Path(__file__).resolve().parents[1]

def wait(app):
    deadline=time.monotonic()+5
    while getattr(app,'oauth_running',False) and time.monotonic()<deadline: time.sleep(.02)
    assert not getattr(app,'oauth_running',False)

def token(path,refresh):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps({'client_id':'fixture','refresh_token':refresh,'token':'access-fixture'}),encoding='utf-8')


def main():
    old=Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:
        project=Path(tmp);os.chdir(project)
        try:
            base=yaml.safe_load((ROOT/'config.example.yaml').read_text());c=copy.deepcopy(base)
            c['youtube'].update(expected_channel_id='UC'+'a'*22,token_path='credentials/token.json')
            c.setdefault('automation_policy',{}).update(channel_name='Old local gaming name',mode='review')
            c['orchestrator']['enabled']=False
            (project/'config.yaml').write_text(yaml.safe_dump(c));(project/'config.example.yaml').write_text(yaml.safe_dump(base));(project/'sources.yaml').write_text('version: 1\nsources: []\n')
            p=create_profile(project,'podcast','UC'+'b'*22,base)
            pc=yaml.safe_load(p.read_text());pc['automation_policy']['channel_name']='Old local podcast name';p.write_text(yaml.safe_dump(pc))
            a=project/'credentials/token.json';b=Path(pc['youtube']['token_path']);token(a,'secret-fixture-a');token(b,'secret-fixture-b')
            for port in range(18700,18800):
                ss=[]
                try:
                    for n in (port+1,port+2):
                        s=socket.socket();ss.append(s);s.bind(('127.0.0.1',n))
                    break
                except OSError:continue
                finally:
                    for s in ss:s.close()
            calls=[]
            def remote(app,yt,interactive):
                calls.append((app.channel,interactive))
                return {'channel_id':yt['expected_channel_id'],'title':'Gaming & <live>' if app.channel=='default' else 'Podcast Verified'}
            with patch('pipeline.channel_connection.check_remote',side_effect=remote):
                m=Master(project,port)
                try:
                    for app in m.apps.values():wait(app)
                    assert sorted(calls)==[('default',False),('podcast',False)]
                    assert m.status()['default']['oauth']['title']=='Gaming & <live>'
                    assert m.status()['podcast']['oauth']['verified']
                    body=m.page();assert 'Gaming &amp; &lt;live&gt;' in body and 'Channel details' in body and 'cf-create-profile' in body and 'Edit storage &amp; schedule' in body
                    app=m.apps['podcast'];url=f'http://127.0.0.1:{m.servers["podcast"].server_port}'
                    with urlopen(url+'/automation-setup',timeout=10) as r: assert 'Verified: Podcast Verified' in r.read().decode()
                    assert 'secret-fixture' not in json.dumps(m.status()) and 'secret-fixture' not in body
                    assert verified_destination(app)==pc['youtube']['expected_channel_id']
                    # A normal access-token refresh keeps the identity binding.
                    t=json.loads(b.read_text());t['token']='new-access';b.write_text(json.dumps(t));assert verified_destination(app)
                    # Replaced refresh token cannot inherit verified state.
                    token(b,'replacement-secret');assert not verified_destination(app);assert connection_status(app)['state']=='changed'
                    # Profile-specific media totals do not count another profile's assets.
                    for name,size in [('default',2),('podcast',5)]:
                        d=project/'data/creator_jobs'/name;d.mkdir(parents=True,exist_ok=True);(d/'fixture.mp4').write_bytes(b'0'*(size*1024*1024))
                    from pipeline.channel_details import media_usage
                    assert media_usage(m.apps['default'])==.002 and media_usage(app)==.005
                    assert details(app)['media_budget_gib']==30
                    with patch('pipeline.channel_connection.check_remote',return_value={'channel_id':'UC'+'a'*22,'title':'Wrong account'}):
                        start_verification(app);wait(app);assert not verified_destination(app) and connection_status(app)['state']=='mismatch'
                    token(b,'secret-fixture-b');start_verification(app);wait(app);assert verified_destination(app)
                finally:m.close()
            # Restart offline: cached title may be displayed, never accepted as verification.
            with patch('pipeline.channel_connection.check_remote',side_effect=ConnectionError('secret fixture')):
                m=Master(project,port)
                try:
                    for app in m.apps.values():wait(app)
                    app=m.apps['podcast'];s=connection_status(app);assert s['last_known'] and s['title']=='Podcast Verified' and not s['verified'] and not verified_destination(app)
                    assert 'secret fixture' not in json.dumps(m.status())
                finally:m.close()
        finally:os.chdir(old)
    print('PASS: silent startup checks, saved verified names, token replacement, wrong account and offline refusal, independent media totals and master/automation UI')

if __name__=='__main__':main()
