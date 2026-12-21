"""Disposable offline fixtures. No real account or Google network calls."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from pipeline import workspace_auth as wa, channel_lifecycle as cl
from pipeline.channel_profiles import create_profile
from pipeline.application_lock import ApplicationLock
from pipeline.release_guard import MARKER, MARKER_TEXT
from tools.workspace_erase import operate
from clipforge_desktop import account_command

PASSWORD = 'fixture-only-password-123'

class ErasureTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base=Path(self.temp.name)
        self.source=base/'original'
        self.source.mkdir()
        self.outside=self.source/'keep.txt'
        self.outside.write_text('unchanged')
        self.root=base/'clipforge-alice'
        self.root.mkdir()
        for rel in ('clipforge.py','pipeline/master_dashboard.py','config.example.yaml'):
            p=self.root/rel
            p.parent.mkdir(exist_ok=True)
            p.write_text('# fixture')
        (self.root/'data/profiles').mkdir(parents=True)
        (self.root/'credentials').mkdir()
        (self.root/'pipeline/workspace_auth.py').write_bytes(Path(wa.__file__).read_bytes())
        (self.root/wa.ACCOUNT_FILE).write_text(json.dumps(wa.new_account('alice',PASSWORD,'UTC')))
        (self.root/MARKER).write_text(MARKER_TEXT)
        self.config=create_profile(self.root,'alpha','UC'+'x'*22,{},require_consent=True)
        self.token=self.root/'credentials/profiles/alpha/token.json'
        self.token.parent.mkdir(parents=True,exist_ok=True)
        self.token.write_text(json.dumps({'refresh_token':'fixture-a'}))
        self.media=self.root/'local-media.txt'
        self.media.write_text('fixture')

    def erase(self, **kw):
        args=dict(apply=True,password=PASSWORD,confirmation='REVOKE AND ERASE alice',
                  shared_grant_ack=True,revoke_online=True)
        args.update(kw)
        return operate(self.root,self.source,**args)

    def test_wrong_password_and_no_ack(self):
        send=Mock(return_value=True)
        for kw in (dict(password='incorrect'),dict(shared_grant_ack=False),dict(confirmation='wrong')):
            with self.assertRaises(ValueError): self.erase(send=send,**kw)
        send.assert_not_called()
        self.assertTrue(self.media.exists())

    def test_active_lock(self):
        send=Mock(return_value=True)
        with ApplicationLock(self.root/'data/master.lock'):
            with self.assertRaises(RuntimeError): self.erase(send=send)
        send.assert_not_called()

    def test_revoke_and_remove(self):
        self.token.with_name('playlist_token.json').write_bytes(self.token.read_bytes())
        def send(token):
            cfg=cl.read_config(self.config)
            self.assertTrue(cfg['editing_v12']['pause_uploads'])
            self.assertFalse(cfg['publishing']['auto_upload'])
            self.assertTrue(self.media.exists())
            self.assertEqual(token,'fixture-a')
            return True
        mock=Mock(side_effect=send)
        report=self.erase(send=mock)
        mock.assert_called_once()
        self.assertTrue(report['erased'])
        self.assertFalse(self.root.exists())
        self.assertEqual(self.outside.read_text(),'unchanged')

    def test_partial_failure_then_external_review(self):
        self.token.with_name('playlist_token.json').write_text(json.dumps({'refresh_token':'fixture-b'}))
        send=Mock(side_effect=[True,False])
        with self.assertRaisesRegex(ValueError,'not fully confirmed'): self.erase(send=send)
        self.assertEqual(send.call_count,2)
        self.assertTrue(self.token.exists())
        self.assertTrue(self.media.exists())
        self.assertTrue(cl.read_config(self.config)['editing_v12']['pause_uploads'])
        external=Mock()
        result=self.erase(revoke_online=False,external_verified=True,send=external)
        external.assert_not_called()
        self.assertTrue(result['erased'])

    def test_orphan_and_restricted_guard(self):
        orphan=self.root/'backup/token.json'
        orphan.parent.mkdir()
        orphan.write_text('{}')
        send=Mock(return_value=True)
        with self.assertRaisesRegex(ValueError,'Untracked'): self.erase(send=send)
        (self.root/MARKER).unlink()
        with self.assertRaisesRegex(ValueError,'restricted'): self.erase(send=send)
        send.assert_not_called()
        self.assertTrue(self.media.exists())

    def test_no_saved_token_requires_external_review(self):
        self.token.unlink()
        send=Mock(return_value=True)
        with self.assertRaisesRegex(ValueError,'No saved grants'): self.erase(send=send)
        send.assert_not_called()

    def test_launcher_command(self):
        command=account_command(self.source,'delete-workspace',workspace=self.root)
        self.assertEqual(command[-4:],['--workspace',str(self.root),'--apply','--revoke-and-erase'])

if __name__=='__main__':
    unittest.main(verbosity=2)
