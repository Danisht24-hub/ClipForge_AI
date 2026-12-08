"""Offline regression: remote schedule count, isolation, cache and dashboard wiring."""
import json
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from pipeline.youtube_schedule_status import scan, ScheduleSnapshot
from pipeline.dashboard_ux import MASTER_JS

NOW=datetime.now(timezone.utc)
FUTURE=(NOW+timedelta(days=1)).isoformat()
PAST=(NOW-timedelta(days=1)).isoformat()
CID='UC'+'a'*22

def item(vid, when=FUTURE, privacy='private', state='processed', channel=CID):
    return {'id':vid,'snippet':{'channelId':channel,'title':'<test> '+vid},'status':{'publishAt':when,'privacyStatus':privacy,'uploadStatus':state}}

class FakeAPI:
    def __init__(self):
        self.calls=[]
        self.items={'a':item('a'),'b':item('b',state='uploaded'),'public':item('public',privacy='public'),'past':item('past',when=PAST),'private':item('private',when=None),'failed':item('failed',state='failed')}
        self.pages=[['a','public','past'],['a','b','private','failed']]
    def channels(self): return self.resource('channels')
    def playlistItems(self): return self.resource('playlist')
    def videos(self): return self.resource('videos')
    def resource(self,kind):
        def call(**kwargs):
            self.calls.append((kind,kwargs))
            if kind=='channels': result={'items':[{'id':CID,'contentDetails':{'relatedPlaylists':{'uploads':'UU_test'}}}]}
            elif kind=='playlist':
                n=int(kwargs.get('pageToken','0'));result={'items':[{'contentDetails':{'videoId':i}} for i in self.pages[n]]}
                if n+1<len(self.pages):result['nextPageToken']=str(n+1)
            else: result={'items':[self.items[i] for i in kwargs['id'].split(',') if i in self.items]}
            return SimpleNamespace(execute=lambda:result)
        return SimpleNamespace(list=call)

def wait(snapshot):
    end=time.monotonic()+3
    while snapshot.busy and time.monotonic()<end:time.sleep(.01)
    assert not snapshot.busy

def main():
    api=FakeAPI(); result=scan(api,CID,NOW)
    assert result['complete'] and [r['id'] for r in result['rows']]==['a','b'] and result['scanned']==6
    assert sum(r['processing'] for r in result['rows'])==1
    assert len(api.calls)==5
    assert not scan(FakeAPI(),CID,NOW,max_pages=1)['complete']
    api=FakeAPI();del api.items['a'];assert not scan(api,CID,NOW)['complete']
    api=FakeAPI();api.items['a']=item('a',channel='UC'+'b'*22);assert not scan(api,CID,NOW)['complete']
    try: scan(FakeAPI(),'UC'+'b'*22,NOW)
    except ValueError: pass
    else: raise AssertionError('wrong destination accepted')
    with tempfile.TemporaryDirectory() as td:
        root=Path(td); token=root/'token.json';token.write_text(json.dumps({'refresh_token':'fixture-a','client_id':'test'}));app=SimpleNamespace(root=root,channel='default',control_lock=threading.RLock(),config={'youtube':{'expected_channel_id':CID,'token_path':'token.json'}})
        snap=ScheduleSnapshot()
        with patch('pipeline.youtube_schedule_status.remote_scan',return_value=result) as remote:
            assert snap.poll(app)['count'] is None;wait(snap)
            for _ in range(10):assert snap.poll(app)['count']==2
            snap.poll(app,force=True);assert remote.call_count==1
            assert snap.poll(app)['state']=='verified'
            assert snap.poll(app)['next_at'].endswith('IST')
        with patch('pipeline.youtube_schedule_status.remote_scan',side_effect=RuntimeError('private credential')):
            snap.last_attempt=float('-inf');snap.poll(app,force=True);wait(snap)
            status=snap.poll(app);assert status['state']=='stale' and status['count']==2 and 'private credential' not in json.dumps(status)
            token.write_text(json.dumps({'refresh_token':'fixture-b','client_id':'test'}));assert snap.poll(app)['count'] is None;wait(snap)
            assert snap.poll(app)['state']=='unavailable'
        token.unlink();assert snap.poll(app)['count'] is None
    # Real Master page/status integration with two isolated profiles, no network.
    import os
    import yaml
    from pipeline.master_dashboard import Master
    from pipeline.channel_profiles import create_profile
    root_source=Path(__file__).resolve().parents[1]
    cwd=Path.cwd()
    with tempfile.TemporaryDirectory() as td:
        root=Path(td);os.chdir(root)
        try:
            cfg=yaml.safe_load((root_source/'config.example.yaml').read_text())
            cfg['youtube'].update(expected_channel_id=CID,token_path='credentials/token.json')
            cfg['orchestrator']['enabled']=False
            (root/'config.yaml').write_text(yaml.safe_dump(cfg));(root/'config.example.yaml').write_text(yaml.safe_dump(cfg));(root/'sources.yaml').write_text('version: 1\nsources: []\n')
            pc=create_profile(root,'podcast','UC'+'b'*22,cfg)
            for path in (root/'config.yaml',pc):
                c=yaml.safe_load(path.read_text());t=root/Path(c['youtube']['token_path']);t.parent.mkdir(parents=True,exist_ok=True);t.write_text(json.dumps({'refresh_token':c['youtube']['expected_channel_id'],'client_id':'fixture'}))
            def remote(root,yt):
                return result if yt['expected_channel_id']==CID else dict(result,rows=[])
            with patch('pipeline.channel_connection.check_remote',side_effect=lambda app,yt,interactive:{'channel_id':yt['expected_channel_id'],'title':app.channel}),patch('pipeline.youtube_schedule_status.remote_scan',side_effect=remote):
                master=Master(root,18782)
                try:
                    assert master.page().count('Scheduled on YouTube')==2
                    master.status()
                    for snapshot in master.schedule_snapshots.values():wait(snapshot)
                    status=master.status();assert status['default']['youtube_schedule']['count']==2 and status['podcast']['youtube_schedule']['count']==0
                    assert 'schedule check requested' in master.action({'action':'refresh_schedules','profile':'podcast'})
                finally: master.close()
        finally: os.chdir(cwd)
    assert 'cf-yt-number' in MASTER_JS and 'yt.complete' in MASTER_JS and 'textContent' in MASTER_JS
    print('PASS: authenticated channel scan, pagination, counts, partial scan, wrong-channel rejection, refresh throttling, stale/error state, token isolation and UI bindings')
if __name__=='__main__':main()
