"""Offline coverage of actual desktop-client provisioning and staged channel checks."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch, Mock
from pipeline.channel_connection import prepare_desktop_client, check_remote, start_verification
from pipeline.oauth_errors import AuthFailure


def client(marker='fixture-client'):
    return {'installed':{'client_id':marker+'.apps.googleusercontent.com','client_secret':'test-only-not-a-real-secret','auth_uri':'https://accounts.google.com/o/oauth2/auth','token_uri':'https://oauth2.googleapis.com/token','redirect_uris':['http://localhost']}}


class Provision(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.dest=self.root/'credentials/profiles/podcast/client_secrets.json'
        self.token=self.dest.with_name('token.json')
        self.source=self.root/'credentials/client_secrets.json';self.source.parent.mkdir()
        self.source.write_text(json.dumps(client()))
        self.yt=dict(client_secrets=str(self.dest),token_path=str(self.token),expected_channel_id='UC'+'a'*22)
        self.app=types.SimpleNamespace(root=self.root,channel='podcast',config={'youtube':self.yt},control_lock=threading.RLock())
        self.app.config_path=self.root/'config.yaml';self.app.config_path.write_text('youtube: {}');self.app.original=self.app.config_path.read_bytes()
        self.app.child=None;self.app._cleanup_exited=lambda:None
    def test_copy_only_client(self):
        original=self.source.read_bytes();(self.source.parent/'token.json').write_text('unrelated-grant')
        self.assertTrue(prepare_desktop_client(self.app,self.yt))
        self.assertEqual(json.loads(self.dest.read_text()),client())
        self.assertFalse(self.token.exists());self.assertEqual(self.source.read_bytes(),original)
        self.assertEqual((self.source.parent/'token.json').read_text(),'unrelated-grant')
        self.assertFalse(prepare_desktop_client(self.app,self.yt))
    def test_existing_client_preserved(self):
        self.dest.parent.mkdir(parents=True);self.dest.write_text(json.dumps(client('another-fixture')))
        original=self.dest.read_bytes();self.assertFalse(prepare_desktop_client(self.app,self.yt));self.assertEqual(self.dest.read_bytes(),original)
    def test_missing_invalid_source_and_token(self):
        self.source.unlink()
        with self.assertRaises(AuthFailure) as cm:prepare_desktop_client(self.app,self.yt)
        self.assertEqual(cm.exception.state,'client_setup_required');self.assertFalse(self.dest.exists())
        for obj in [{'web':client()['installed']},{'refresh_token':'fixture'}, {'installed':dict(client()['installed'],token_uri='https://invalid.example/token')}]:
            self.source.write_text(json.dumps(obj))
            with self.assertRaises(ValueError):prepare_desktop_client(self.app,self.yt)
            self.assertFalse(self.dest.exists())
    def test_path_protection(self):
        for dest in [self.root/'credentials/profiles/other/client_secrets.json',self.root/'outside.json',self.token]:
            with self.assertRaises(ValueError):prepare_desktop_client(self.app,dict(self.yt,client_secrets=str(dest)))
        self.dest.parent.mkdir(parents=True)
        try:os.link(self.source,self.dest)
        except OSError:self.skipTest('Hard links unavailable')
        with self.assertRaises(ValueError):prepare_desktop_client(self.app,self.yt)
        self.assertEqual(json.loads(self.source.read_text()),client())
    def test_staged_consent_and_read_only(self):
        saved=[];flags=[];expected=self.yt['expected_channel_id'];api=Mock()
        class FakeAuth:
            returned=expected
            def __init__(self,client_path,token_path): self.token_path=token_path
            def authenticate(self,interactive=True,*,force_consent=False):
                flags.append((interactive,force_consent));self.save_credentials('new-fixture-grant');return api
            def get_channel_info(self,api):return {'channel_id':self.returned,'title':'Fixture'}
            def save_credentials(self,credentials):saved.append((self.token_path,credentials))
        module=types.ModuleType('pipeline.youtube_auth');module.YouTubeAuth=FakeAuth
        with patch.dict(sys.modules,{'pipeline.youtube_auth':module}):
            check_remote(self.app,self.yt,False);self.assertFalse(self.dest.exists());self.assertEqual(saved,[])
            FakeAuth.returned='UC'+'b'*22
            check_remote(self.app,self.yt,True);self.assertTrue(self.dest.exists());self.assertEqual(saved,[])
            FakeAuth.returned=expected
            check_remote(self.app,dict(self.yt,_force_consent=True),True)
            self.assertEqual(saved,[(self.token,'new-fixture-grant')]);self.assertEqual(flags[-1],(True,True));self.assertEqual(api.close.call_count,3)
    def test_mismatch_retry_explicit(self):
        self.app.oauth_state='mismatch'
        with patch('pipeline.channel_connection.check_remote',return_value={'channel_id':'UC'+'b'*22}) as remote:
            start_verification(self.app,interactive=True)
            import time
            for _ in range(100):
                if not self.app.oauth_running:break
                time.sleep(.01)
            self.assertFalse(self.app.oauth_running);self.assertEqual(self.app.oauth_state,'mismatch')
            self.assertTrue(remote.call_args.args[1]['_force_consent'])

    def test_real_check_remote_saves_without_token_busy_and_avoids_schedule_deadlock(self):
        import time
        from pipeline.token_store import acquire_token_lock, read_token
        from pipeline.youtube_schedule_status import ScheduleSnapshot
        import pipeline.youtube_auth as ya
        self.app.config['privacy_consent'] = True
        self.app.config['privacy_consent_required'] = False
        self.app.config_path.write_text('privacy_consent: true\nprivacy_consent_required: false\nyoutube: {}\n', encoding='utf-8')
        self.app.original = self.app.config_path.read_bytes()

        class FakeCred:
            def __init__(self, tok='fresh-tok', rtok='fresh-rtok', valid=True):
                self.token = tok
                self.refresh_token = rtok
                self.valid = valid
            def to_json(self):
                return json.dumps({'token': self.token, 'refresh_token': self.refresh_token, 'client_id': client()['installed']['client_id']})
            def refresh(self, _req):
                self.token = 'refreshed-tok'
                self.valid = True

        # 1) Interactive connect must not self-deadlock on real YouTubeAuth.save_credentials -> token_busy
        api = Mock()
        with patch.object(ya.InstalledAppFlow, 'from_client_secrets_file') as flow, \
             patch.object(ya, 'build', return_value=api), \
             patch.object(ya.YouTubeAuth, 'get_channel_info', return_value={'channel_id': self.yt['expected_channel_id'], 'title': 'Real Flow'}):
            flow.return_value.run_local_server.return_value = FakeCred()
            info = check_remote(self.app, self.yt, interactive=True)
        self.assertEqual(info['channel_id'], self.yt['expected_channel_id'])
        self.assertEqual(read_token(self.token)['refresh_token'], 'fresh-rtok')

        # 2) Same-thread re-entry works, while another thread is still excluded until release
        other_errors = []
        entered = threading.Event()
        with acquire_token_lock(self.token):
            with acquire_token_lock(self.token):
                def contender():
                    try:
                        with acquire_token_lock(self.token, nonblocking=False, timeout=0.15):
                            entered.set()
                    except AuthFailure as exc:
                        other_errors.append(exc.state)
                t = threading.Thread(target=contender)
                t.start(); t.join(timeout=2)
        self.assertFalse(entered.is_set())
        self.assertEqual(other_errors, ['token_busy'])

        # 3) Concurrent AB-BA race: check_remote holds control_lock waiting for token_lock while
        # remote_scan holds token_lock and calls before_save=still_allowed -> zero deadlock, zero token_busy!
        snap = ScheduleSnapshot()
        in_scan_lock = threading.Event()
        control_acquired = threading.Event()
        scan_outcome = []

        def fake_scan(root, yt, *, before_save=None):
            with acquire_token_lock(self.token):
                in_scan_lock.set()
                control_acquired.wait(timeout=2)
                ok = before_save()
                scan_outcome.append(ok)
                if not ok:
                    raise AuthFailure('changed')
            return {'rows': [], 'attention': [], 'count': 0}

        t0 = time.monotonic()
        with patch('pipeline.youtube_schedule_status.remote_scan', fake_scan):
            snap.poll(self.app, force=True)
            self.assertTrue(in_scan_lock.wait(timeout=2))
            with self.app.control_lock:
                control_acquired.set()
                with acquire_token_lock(self.token, timeout=2.0):
                    pass
            for _ in range(200):
                with snap.lock:
                    if not snap.busy:
                        break
                time.sleep(0.01)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 2.0)
        self.assertEqual(scan_outcome, [False])
        with snap.lock:
            self.assertFalse(snap.busy)
            self.assertIsNone(snap.result)

if __name__=='__main__':unittest.main(verbosity=2)
