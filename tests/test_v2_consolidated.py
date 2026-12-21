"""Offline regression for the V2.0 candidate safeguards (no network)."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import yaml
from pipeline import release_guard as guard, local_source_policy as lp, workspace_auth as wa
from pipeline.application_lock import ApplicationLock
from pipeline.channel_profiles import create_profile
from pipeline.channel_lifecycle import configurations
from tools import local_inbox as inbox
from tools.v2_health_audit import age, audit
from datetime import datetime, timezone

class ReleaseTests(unittest.TestCase):
    def test_restricted_distribution(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);self.assertFalse(guard.restricted(root))
            (root/guard.MARKER).write_text(guard.MARKER_TEXT)
            with patch.object(guard,'ROOT',root):
                self.assertTrue(lp.local_only({'source_acquisition':'legacy_development'}))
                with self.assertRaises(ValueError):lp.require_remote({})
            (root/guard.MARKER).unlink()
            (root/wa.ACCOUNT_FILE).write_text('fixture')
            self.assertTrue(guard.restricted(root))
    def test_cross_workspace_render_lock(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            with patch('pipeline.application_lock.resource_path',return_value=root/'global.lock'):
                a=ApplicationLock(root/'a/shared_processing.lock');b=ApplicationLock(root/'b/shared_processing.lock')
                self.assertTrue(a.acquire());self.assertFalse(b.acquire());a.release()
                self.assertTrue(b.acquire());b.release()
    def test_shared_config_and_duplicate_destination(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);(root/guard.MARKER).write_text(guard.MARKER_TEXT)
            a=create_profile(root,'alpha','UC'+'a'*22,{})
            b=create_profile(root,'bravo','UC'+'b'*22,{})
            wa.validate_profiles(root,configurations(root))
            cfg=yaml.safe_load(b.read_text());cfg['publishing']['database_path']=yaml.safe_load(a.read_text())['publishing']['database_path'];b.write_text(yaml.safe_dump(cfg))
            with self.assertRaisesRegex(ValueError,'share'):wa.validate_profiles(root,configurations(root))
    def test_receipt_and_claim(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);raw=root/'raw';raw.mkdir();p=raw/'fixture.mp4';p.write_bytes(b'fixture')
            sha=inbox.authorize(root,raw,p.name);side=raw/(p.name+'.clipforge-rights.json')
            self.assertEqual(inbox.verified(root,raw,side),(p,sha))
            with self.assertRaises(FileExistsError):inbox.authorize(root,raw,p.name)
            db=root/'fixture.db';self.assertTrue(inbox.claim(db,sha));self.assertFalse(inbox.claim(db,sha))
            inbox.finish(db,sha,'review_required');self.assertFalse(inbox.claim(db,sha))
            p.write_bytes(b'changed')
            with self.assertRaises(ValueError):inbox.verified(root,raw,side)
            with self.assertRaises(ValueError):inbox.input_file(root,raw,'../fixture.mp4')
    def test_empty_audit_and_timestamp(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);self.assertEqual(audit(root)['profiles'],0)
            now=datetime.now(timezone.utc);self.assertIsNone(age('bad',now));self.assertIsNone(age('2026-01-01',now))
    @unittest.skipIf(os.name=='nt','symlink creation requires privileges on Windows')
    def test_link_lock_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);p=root/'actual';p.write_bytes(b'keep');q=root/'linked';q.symlink_to(p)
            with self.assertRaises(OSError):
                ApplicationLock(q).acquire()
            self.assertEqual(p.read_bytes(),b'keep')

if __name__=='__main__':unittest.main(verbosity=2)
