"""End-to-end offline feature contracts: private source UI -> config -> workflow.
No live OAuth, download, upload, or original production database is used.
"""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from unittest.mock import Mock, patch
import yaml
from pipeline import release_guard as guard
from pipeline import local_source_policy as lp
from pipeline.privacy_consent import acknowledge, accepted, allowed
from pipeline.automation_ui import source_reference, resolve_source_reference, apply
from pipeline.channel_profiles import create_profile
from pipeline.master_dashboard import Master
from pipeline.application_lock import ApplicationLock
from pipeline.publishing_queue import PublishingQueue
from pipeline.publishing_authorization import PublishingAuthorization
from pipeline.creator_jobs import CreatorJobs, read_json, write_json
from pipeline.intelligent_editing import decide, render, eligible, digest
from pipeline.backlog_quality import revalidate
from test_v152_channel_lifecycle import port_range
from test_v12 import fixture

ROOT=Path(__file__).resolve().parents[1]
DEST='UC'+'a'*22
SOURCE='UC'+'b'*22

class PrivateSources(unittest.TestCase):
    def test_reference_forms_and_rejections(self):
        for v in (SOURCE,'https://www.youtube.com/channel/'+SOURCE,'https://youtube.com/channel/'+SOURCE+'/videos?si=x','youtube.com/channel/'+SOURCE+'/streams'):
            self.assertEqual(source_reference(v),('id',SOURCE))
        for v in ('@Example','https://youtube.com/@Example/streams','www.youtube.com/@Example/videos?si=x'):
            self.assertEqual(source_reference(v),('forHandle','@Example'))
        self.assertEqual(source_reference('https://youtube.com/user/Example'),('forUsername','Example'))
        for v in ('https://evil.example/@Example','https://youtube.com@evil.example/@Example','https://youtube.com:123/@Example','https://youtube.com/watch?v=123','https://youtu.be/abcdefghijk','https://youtube.com/playlist?list=abc','https://youtube.com/c/old','https://youtube.com/@x%2fy','http://youtube.com/@Example'):
            with self.subTest(v=v),self.assertRaises(ValueError): source_reference(v)

    def test_exact_handle_lookup(self):
        api=Mock();api.channels.return_value.list.return_value.execute.return_value={'items':[{'id':SOURCE,'snippet':{'title':'Fixture channel'}}]}
        app=types.SimpleNamespace(root=ROOT,config={'youtube':{'expected_channel_id':DEST}})
        class FakeAuth:
            actual=DEST
            def __init__(self,*args):pass
            def authenticate(self,interactive=True):
                if interactive:raise AssertionError('No interactive OAuth')
                self.save_credentials('never persist this'); return api
            def get_channel_info(self,api):return {'channel_id':self.actual}
            def save_credentials(self,data):raise AssertionError('Unexpected token write')
        mod=types.ModuleType('pipeline.youtube_auth');mod.YouTubeAuth=FakeAuth
        with patch.dict(sys.modules,{'pipeline.youtube_auth':mod}),patch('pipeline.automation_ui.verified_destination',return_value=DEST):
            self.assertEqual(resolve_source_reference(app,'@Example'),(SOURCE,'Fixture channel'))
            api.channels.return_value.list.assert_called_with(part='id,snippet',forHandle='@Example')
            api.channels.return_value.list.return_value.execute.return_value={'items':[]}
            with self.assertRaises(ValueError):resolve_source_reference(app,'@Unknown')
            FakeAuth.actual=SOURCE
            with self.assertRaisesRegex(ValueError,'does not match'):resolve_source_reference(app,'@Example')
        self.assertEqual(api.close.call_count,3)

    def test_migration_guard_and_preservation(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);c={'source_acquisition':'local_only','privacy_consent_required':True,'publishing':{'auto_upload':True,'max_uploads_per_day':3},'lifecycle':{'schedule':True,'publish_times':['10:00']},'automation_policy':{'mode':'automatic_public'}}
            with patch.object(guard,'ROOT',root):
                with self.assertRaises(ValueError):lp.enable_private_sources(root,c,True)
                acknowledge(c); before=copy.deepcopy(c)
                with self.assertRaises(ValueError):lp.enable_private_sources(root,c,False)
                self.assertEqual(c,before)
                lp.enable_private_sources(root,c,True)
                self.assertFalse(lp.local_only(c)); self.assertTrue(accepted(c));self.assertTrue(c['editing_v12']['pause_uploads'])
                self.assertFalse(c['orchestrator']['enabled']);self.assertEqual(c['publishing'],before['publishing']);self.assertEqual(c['lifecycle'],before['lifecycle']);self.assertEqual(c['automation_policy'],before['automation_policy'])
                (root/guard.MARKER).write_text(guard.MARKER_TEXT)
                self.assertTrue(lp.local_only(c))
                with self.assertRaises(ValueError):lp.enable_private_sources(root,before,True)
                with self.assertRaises(ValueError):create_profile(root,'test',DEST,{},private_sources=True)
                (root/guard.MARKER).unlink();(root/'workspace.account.json').write_text('fixture')
                with self.assertRaises(ValueError):create_profile(root,'test',DEST,{},private_sources=True)

    def test_actual_master_source_form(self):
        old=Path.cwd()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);os.chdir(root)
            try:
                base=yaml.safe_load((ROOT/'config.example.yaml').read_text());base['youtube']['expected_channel_id']=DEST;base['orchestrator']['enabled']=False
                (root/'config.yaml').write_text(yaml.safe_dump(base));(root/'config.example.yaml').write_text(yaml.safe_dump(base));(root/'sources.yaml').write_text('version: 1\nsources: []\n')
                with patch.object(guard,'ROOT',root),patch('pipeline.channel_connection.check_remote',side_effect=AssertionError('No network')),patch('pipeline.youtube_schedule_status.remote_scan',side_effect=AssertionError('No network')):
                    m=Master(root,port_range())
                    try:
                        self.assertIn('name="private_sources"',m.page())
                        m.action(dict(action='create',profile='local',channel='UC'+'c'*22,niche='podcast'))
                        m.action(dict(action='create',profile='remote',channel='UC'+'d'*22,niche='gaming',private_sources='yes'))
                        app=m.apps['local']; other=m.apps['remote']; self.assertTrue(lp.local_only(app.config));self.assertFalse(lp.local_only(other.config));self.assertFalse(allowed(other.config))
                        m.action(dict(action='privacy_ack',profile='local',confirm='yes'))
                        url=f'http://127.0.0.1:{m.servers["local"].server_port}'
                        def get(route):
                            with urlopen(url+route,timeout=15) as response:return response.read().decode()
                        def post(raw):
                            with urlopen(Request(url+'/automation-setup',data=urlencode(dict(raw,token=app.token)).encode(),headers={'Content-Type':'application/x-www-form-urlencoded'}),timeout=15) as response:return response.read().decode()
                        body=get('/automation-setup');self.assertIn('Enable authorized YouTube sources',body);self.assertNotIn('name="source_channel"',body)
                        with ApplicationLock(app.orch['instance_lock']):self.assertIn('worker is running',post({'action':'enable_private_sources','confirm_private_sources':'yes'}))
                        self.assertTrue(lp.local_only(app.config))
                        body=post({'action':'enable_private_sources','confirm_private_sources':'yes'});self.assertIn('name="source_channel"',body);self.assertIn('Historical content backfill',body);self.assertIn('name="url"',get('/studio'));self.assertFalse(lp.local_only(app.config))
                        body=post(dict(action='save_source',source_channel='https://youtube.com/channel/'+SOURCE+'/videos',source_category='gaming',layout='gaming_split',facecam_present='yes',verified_facecam='yes',facecam='0.02,0.02,0.28,0.28',enabled='yes',reuse_authorized='yes'))
                        self.assertIn('yt_'+SOURCE,body)
                        saved=yaml.safe_load(Path(app.source['sources_file']).read_text())['sources'];self.assertEqual(len(saved),1);self.assertEqual(saved[0]['channel_id'],SOURCE);self.assertTrue(saved[0]['reuse_authorized'])
                        self.assertEqual(app.config['editing_v12']['verified_facecams']['yt_'+SOURCE],[.02,.02,.28,.28]);self.assertEqual(app.config['creator_source_templates']['yt_'+SOURCE]['requested_layout'],'gaming_split')
                        self.assertEqual(yaml.safe_load(Path(other.source['sources_file']).read_text())['sources'],[])
                        self.assertEqual(yaml.safe_load((root/'sources.yaml').read_text())['sources'],[])
                        post({'action':'save_channel','channel_id':app.config['youtube']['expected_channel_id'],'channel_name':'Fixture','mode':'review'})
                        # Activate real workflow config (do not start workers or contact YouTube).
                        with patch('pipeline.automation_ui.verified_destination',return_value=app.config['youtube']['expected_channel_id']):
                            self.assertIn('Use Start',post({'action':'enable_workflow','confirm_start':'yes'}))
                        self.assertTrue(app.source['enabled']);self.assertTrue(app.proc['auto_enqueue']);self.assertTrue(app.proc['auto_process']);self.assertTrue(app.orch['services']['publishing_handoff'])
                        self.assertIsNone(app.child)
                    finally:m.close()
            finally:os.chdir(old)

    def test_local_receipt_after_switch(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);path=create_profile(root,'fixture',DEST,{},require_consent=True);c=yaml.safe_load(path.read_text());acknowledge(c);c['lifecycle']['protect']=False
            with patch.object(guard,'ROOT',root):
                lp.enable_private_sources(root,c,True);path.write_text(yaml.safe_dump(c));jobs=CreatorJobs(root,path);jobs.raw.mkdir(parents=True,exist_ok=True);source=jobs.raw/'original.mp4';source.write_bytes(b'fixture')
                with patch.object(jobs,'launch_worker',return_value=types.SimpleNamespace(poll=lambda:0)):
                    jid=jobs.submit({'source_type':'local','local':source.name,'authorized':'yes','local_origin':'yes'})
                    spec=read_json(jobs.job(jid)/'job.json');lp.verify_input(jobs.job(jid)/'input.mp4',spec['local_source_receipt'])
                q=PublishingQueue(c['publishing']['database_path']); self.assertTrue(q.add_clip({'clip_id':'local','video_path':str(source),'title':'Local','_local_source_receipt':spec['local_source_receipt']},'fixture',auto_approve=True));clip=q.get_clips()[0];self.assertEqual(clip['status'],'pending_review');self.assertTrue(PublishingAuthorization(c).verify(clip)[0]);self.assertFalse(PublishingAuthorization(c).verify(dict(clip,channel_id='wrong'))[0])
                with self.assertRaisesRegex(ValueError,'Preview'):revalidate(c,clip)
                # Test approval decision on simulated probe outputs, preserving real DB and media hash.
                with patch('pipeline.backlog_quality.verify_media',return_value=30),patch('pipeline.backlog_quality.audio_quality',return_value={'pass':True}),patch('pipeline.backlog_quality.sample_quality',return_value={'pass':True,'vertical':True}):self.assertTrue(revalidate(c,clip,human=True))
                c['editing_v12']['pause_uploads']=False; self.assertTrue(eligible(c,clip));source.write_bytes(b'changed');self.assertFalse(eligible(c,clip))

    def test_adaptive_layout_and_brand(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);src=root/'source.mp4';fixture(src);base=yaml.safe_load((ROOT/'config.example.yaml').read_text());base['video'].update(width=180,height=320,fps=5,encoder='libx264',cpu_preset='ultrafast');base['editing_v12']={'enabled':True,'niche':'mixed','pause_uploads':False,'allow_verified_facecam':True,'verified_facecams':{'fixture':[.02,.02,.28,.28]}};base['_source_context']={'title':'Minecraft gameplay','category':'gaming','source_id':'fixture','url':'https://www.youtube.com/watch?v=abcdefghijk'}
            h={'rank':1,'start':0,'end':30,'duration':30,'score':.9,'transcript':'Minecraft gameplay is exciting.'}
            with patch('pipeline.intelligent_editing.sample_quality',return_value={'pass':True,'vertical':False}),patch('pipeline.creator_tracking.corner_facecam',return_value=(.04,.04,.12,.12)):
                self.assertEqual(decide(base,src,h)['layout'],'gaming_split')
                base['_source_context']['title']='Street interview IRL';self.assertNotEqual(decide(base,src,h)['layout'],'gaming_split')
                base['_source_context']['title']='Podcast episode with Jane';self.assertEqual(decide(base,src,h)['layout'],'blurred_background')
            from pipeline.creator_settings import normalize
            brand=root/'brand.json';brand.write_text(json.dumps({'name':'Fixture channel','duration':2,'animation':'static'}));base['creator_job']=normalize({'category':'podcast','layout':'blurred_background','brand':str(brand),'min_duration':30,'max_duration':60});base['_source_context']['category']='podcast';base['_source_context']['title']='Podcast episode with Jane';h['transcript']=' '.join(['A meaningful conversation about this important topic']*5)
            words=[{'word':word,'start':i*.4,'end':i*.4+.35} for i,word in enumerate(h['transcript'].split())];transcript={'duration':32,'segments':[{'start':0,'end':18,'text':h['transcript'],'words':words}]}
            result=render(base,src,transcript,h,root/'out');ev=result['editing_evidence'];self.assertTrue(ev['branding']['applied'],ev);self.assertEqual(ev['sha256'],digest(result['video']));self.assertAlmostEqual(result['rendered_duration'],32,delta=.5);self.assertEqual(result['duration'],30)

if __name__=='__main__':unittest.main(verbosity=2)
