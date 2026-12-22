"""Offline grant-loss tests: no Google API, no live workspace or media mutation."""
import json
import sqlite3
from contextlib import closing
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch
from pipeline import channel_connection as cc
from pipeline import privacy_consent as consent
from pipeline.channel_profiles import create_profile
from pipeline.channel_lifecycle import read_config
from pipeline.oauth_errors import AuthFailure, GrantUnavailable, confirmed_grant_loss
from pipeline.release_guard import MARKER, MARKER_TEXT

class Checks(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        (self.root/MARKER).write_text(MARKER_TEXT)
        self.path=create_profile(self.root,'alpha','UC'+'a'*22,{},require_consent=True)
        c=read_config(self.path)
        consent.acknowledge(c);c['publishing']['auto_upload']=True
        from pipeline.privacy_revocation import save_config
        save_config(self.path,c)
        self.token=self.root/'credentials/profiles/alpha/token.json'
        self.token.parent.mkdir(parents=True,exist_ok=True)
        self.token.write_text(json.dumps({'client_id':'fixture','refresh_token':'fixture-private','token_uri':'https://oauth2.googleapis.com/token'}))
        self.app=types.SimpleNamespace(root=self.root,channel='alpha',config=c,config_path=self.path,
                                       original=self.path.read_bytes(),control_lock=threading.RLock())
        self.db=self.root/Path(c['publishing']['database_path'])
        self.db.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.db)) as d, d:
            d.execute('CREATE TABLE IF NOT EXISTS publishing_queue(id INTEGER PRIMARY KEY,channel_id TEXT)')
            d.execute('CREATE TABLE IF NOT EXISTS analytics_snapshots(id INTEGER PRIMARY KEY,queue_id INTEGER,observed_at TEXT)')
            # create_profile may initialize no DB; create only simple required schema
            d.execute("INSERT INTO publishing_queue(id,channel_id) VALUES (1,'alpha')")
            d.execute("INSERT INTO analytics_snapshots(id,queue_id,observed_at) VALUES(1,1,'fixture')")
        self.media=self.root/'local-media.txt';self.media.write_text('private local file')

    def verify(self, error):
        with patch('pipeline.channel_connection.check_remote',side_effect=error):
            cc.start_verification(self.app)
            until=time.monotonic()+5
            while self.app.oauth_running and time.monotonic()<until:time.sleep(.01)
            self.assertFalse(self.app.oauth_running)

    def rows(self):
        with closing(sqlite3.connect(self.db)) as d, d:return d.execute('SELECT COUNT(*) FROM analytics_snapshots').fetchone()[0]

    def test_confirmed_loss_pauses_and_cleans_cache(self):
        self.verify(GrantUnavailable())
        c=read_config(self.path)
        self.assertTrue(c['oauth_grant_review_required'])
        self.assertFalse(consent.allowed(c))
        self.assertTrue(c['editing_v12']['pause_uploads'])
        self.assertFalse(c['publishing']['auto_upload'])
        self.assertEqual(self.rows(),0)
        self.assertTrue(self.token.exists())
        self.assertEqual(self.media.read_text(),'private local file')
        with self.assertRaises(ValueError):consent.acknowledge(c)

    def test_disconnect_allows_explicit_reacknowledgement(self):
        from pipeline.master_dashboard import Master
        self.verify(GrantUnavailable())
        m=Master.__new__(Master)
        self.app._cleanup_exited=lambda: None
        self.app.child=None
        m.root=self.root;m.apps={'alpha':self.app}
        m.request_gates={'alpha':threading.RLock()}
        m.schedule_snapshots={'alpha':types.SimpleNamespace(busy=False)}
        m.desired={'alpha'};m.restart_after={};m.restart_delay={}
        with patch('pipeline.application_lock.resource_path',return_value=self.root/'render.lock'):
            with self.assertRaises(ValueError):
                m.privacy_action('privacy_ack','alpha',{'confirm':'yes'})
            m.privacy_action('privacy_disconnect','alpha',{'confirm':'yes','disconnect_name':'alpha'})
            self.assertFalse(self.token.exists())
            self.assertFalse(consent.allowed(read_config(self.path)))
            m.privacy_action('privacy_ack','alpha',{'confirm':'yes'})
        c=read_config(self.path)
        self.assertNotIn('oauth_grant_review_required',c)
        self.assertTrue(consent.allowed(c))
        self.assertFalse(c['publishing']['auto_upload'])
        self.assertTrue(c['editing_v12']['pause_uploads'])
        self.assertEqual(self.media.read_text(),'private local file')

    def test_transient_and_generic_error_not_grant_loss(self):
        for state in ('network_error','quota_wait','oauth_config_error','reconnect_required'):
            self.verify(AuthFailure(state))
            self.assertNotIn('oauth_grant_review_required',read_config(self.path))
            self.assertEqual(self.rows(),1)
        self.assertFalse(confirmed_grant_loss(AuthFailure('reconnect_required')))

    def test_replaced_grant_preserved(self):
        def replace(*args):
            self.token.write_text(json.dumps({'client_id':'fixture','refresh_token':'new-fixture'}))
            raise GrantUnavailable()
        with patch('pipeline.channel_connection.check_remote',side_effect=replace):
            cc.start_verification(self.app)
            until=time.monotonic()+5
            while self.app.oauth_running and time.monotonic()<until:time.sleep(.01)
        self.assertEqual(self.app.oauth_state,'changed')
        self.assertEqual(self.rows(),1)
        self.assertNotIn('oauth_grant_review_required',read_config(self.path))

    def test_failed_analytics_cleanup_still_blocks(self):
        with patch('pipeline.compliance_maintenance.erase_authorized_analytics',side_effect=OSError('fixture')):
            self.verify(GrantUnavailable())
        self.assertTrue(read_config(self.path)['oauth_grant_review_required'])
        self.assertEqual(self.rows(),1)
        self.assertFalse(consent.allowed(read_config(self.path)))

    def test_real_sdk_structured_refresh_failure(self):
        try:
            from google.auth.exceptions import RefreshError
            from pipeline import youtube_auth as module
        except ImportError:
            self.skipTest('Optional Google SDK missing')
        self.assertTrue(confirmed_grant_loss(RefreshError('fixture',{'error':'invalid_grant'})))
        self.assertFalse(confirmed_grant_loss(RefreshError('invalid_grant')))
        self.assertFalse(confirmed_grant_loss(RefreshError('fixture',{'error':'invalid_grant','error_subtype':'invalid_rapt'})))
        self.assertFalse(confirmed_grant_loss(RefreshError('fixture',{'error':'temporarily_unavailable'})))
        from unittest.mock import Mock
        creds=Mock(valid=True,refresh_token='fixture')
        creds.refresh.side_effect=RefreshError('fixture',{'error':'invalid_grant'})
        a=module.YouTubeAuth(self.root/'client.json',self.token)
        with patch.object(module.Credentials,'from_authorized_user_file',return_value=creds), patch.object(module,'build') as build:
            with self.assertRaises(GrantUnavailable):a.authenticate(interactive=False,force_refresh=True)
            creds.refresh.assert_called_once()
            build.assert_not_called()

    def test_background_call_forces_refresh(self):
        # Fake SDK boundary; verify no popup and explicit refresh request.
        from unittest.mock import Mock
        Auth=Mock(); auth=Auth.return_value
        auth.get_channel_info.return_value={'channel_id':'UC'+'a'*22}
        # Class inheritance in check_remote requires a real class.
        class Fake:
            def __init__(self,*args):pass
            def authenticate(self,**kwargs):
                auth.authenticate(**kwargs);return Mock()
            def get_channel_info(self,api):return {'channel_id':'UC'+'a'*22}
        with patch.dict('sys.modules',{'pipeline.youtube_auth':types.SimpleNamespace(YouTubeAuth=Fake)}):
            cc.check_remote(self.app,self.app.config['youtube'],False)
        self.assertTrue(auth.authenticate.call_args.kwargs['force_refresh'])
        self.assertFalse(auth.authenticate.call_args.kwargs['interactive'])

if __name__=='__main__':unittest.main(verbosity=2)
