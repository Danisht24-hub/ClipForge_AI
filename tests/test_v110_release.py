"""Offline timezone and guarded workspace erasure tests. No Google calls."""
import json
import tempfile
import unittest
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pipeline import lifecycle as lc, workspace_auth as wa
from pipeline.channel_profiles import create_profile
from pipeline.application_lock import ApplicationLock
from tools.workspace_erase import operate
import yaml

PASSWORD='fixture-only-password-123'
CHANNEL='UC'+'x'*22
NOW=datetime(2026,12,4,0,0,tzinfo=timezone.utc)
class Recovery:
    def __init__(self,rows=()): self.rows=list(rows)
    def get_states(self): return self.rows

def config(zone='UTC',times=None):
    return {'lifecycle':{'publish_timezone':zone,'backlog_days':1,'publish_times':times or ['10:00','14:00','18:00']}}

def reservation(at,channel=CHANNEL):
    return dict(destination_channel_id=channel,publish_at=at,state='completed',schedule_confirmed=True)

class ReleaseTests(unittest.TestCase):
    def test_backward_compatible_and_utc(self):
        self.assertEqual(lc.choose_slot({},Recovery(),CHANNEL,NOW),'2026-12-04T04:30:00+00:00')
        self.assertEqual(lc.choose_slot(config(),Recovery(),CHANNEL,NOW),'2026-12-04T10:00:00+00:00')
        for invalid in ('../UTC','No/SuchZone',None):
            with self.assertRaises(ValueError):lc.settings(config(invalid))
    def test_existing_reservations_preserved(self):
        rows=[reservation('2026-12-04T04:30:00+00:00'),reservation('2026-12-04T08:30:00+00:00')]
        before=json.dumps(rows)
        c=config();r=Recovery(rows)
        self.assertEqual(lc.choose_slot(c,r,CHANNEL,NOW),'2026-12-04T10:00:00+00:00')
        self.assertEqual(lc.backlog_status(c,rows,CHANNEL,NOW)['open'],1)
        r.rows.append(reservation('2026-12-04T10:00:00+00:00'))
        self.assertIsNone(lc.choose_slot(c,r,CHANNEL,NOW))
        self.assertEqual(lc.backlog_status(c,r.rows,CHANNEL,NOW)['open'],0)
        self.assertEqual(json.dumps(rows),before)
    def test_dst(self):
        try: z=ZoneInfo('America/New_York')
        except ZoneInfoNotFoundError:self.skipTest('IANA tzdata unavailable')
        self.assertIsNone(lc.slot_utc(date(2026,3,8),'02:30',z))
        self.assertEqual(lc.slot_utc(date(2026,11,1),'01:30',z),datetime(2026,11,1,5,30,tzinfo=timezone.utc))
        c=config('America/New_York',['02:30','10:00'])
        now=datetime(2026,3,8,0,0,tzinfo=timezone.utc)+timedelta(hours=5)
        self.assertEqual(lc.choose_slot(c,Recovery(),CHANNEL,now),'2026-03-08T14:00:00+00:00')
    def fixture(self,root):
        root.mkdir();(root/'data/profiles').mkdir(parents=True);(root/'credentials').mkdir()
        for rel in ('clipforge.py','pipeline/master_dashboard.py','config.example.yaml'):
            p=root/rel;p.parent.mkdir(exist_ok=True);p.write_text('# fixture',encoding='utf-8')
        (root/'pipeline/workspace_auth.py').write_bytes(Path(wa.__file__).read_bytes())
        (root/wa.ACCOUNT_FILE).write_text(json.dumps(wa.new_account('alice',PASSWORD,'UTC')),encoding='utf-8')
    def test_new_profile_timezone(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'clipforge-alice';self.fixture(root)
            p=create_profile(root,'alpha',CHANNEL,{},require_consent=True)
            cfg=yaml.safe_load(p.read_text());self.assertEqual(cfg['lifecycle']['publish_timezone'],'UTC')
            self.assertFalse(cfg['publishing']['auto_upload'])
    def test_erasure_guard_and_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            base=Path(td);source=base/'original';source.mkdir();(source/'keep.txt').write_text('keep')
            root=base/'clipforge-alice';self.fixture(root);(root/'output').mkdir();(root/'output/private.txt').write_text('fixture')
            with self.assertRaises(ValueError):operate(source,source,apply=True,password=PASSWORD,confirmation='ERASE alice',remote_revoked=True)
            with self.assertRaises(ValueError):operate(root,source,apply=True,password='wrong-password',confirmation='ERASE alice',remote_revoked=True)
            with ApplicationLock(root/'data/master.lock'):
                with self.assertRaises(RuntimeError):operate(root,source)
            token=root/'credentials/token.json';token.write_text('fixture')
            self.assertTrue(operate(root,source)['blockers']);self.assertTrue(token.exists())
            with self.assertRaises(ValueError):operate(root,source,apply=True,password=PASSWORD,confirmation='ERASE alice',remote_revoked=True)
            token.unlink();self.assertFalse(operate(root,source)['blockers']);self.assertTrue(root.exists())
            result=operate(root,source,apply=True,password=PASSWORD,confirmation='ERASE alice',remote_revoked=True)
            self.assertTrue(result['erased']);self.assertFalse(root.exists());self.assertEqual((source/'keep.txt').read_text(),'keep')
    def test_candidate_excludes_private_data(self):
        from tools.build_release_candidate import export, EXTRA
        from pipeline import workspace_setup as ws
        from unittest.mock import patch
        import zipfile, hashlib
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'source';root.mkdir();out=Path(td)/'private-test.zip'
            template=b'paths:\n  raw: data/raw\n'
            for rel in set((*ws.REQUIRED,*EXTRA)):
                f=root/rel;f.parent.mkdir(parents=True,exist_ok=True);f.write_bytes(template if rel=='config.example.yaml' else b'# fixture\n')
            for rel in ('credentials/token.json','data/private.mp4','config.yaml','workspace.erasing-test','assets/private.png'):
                f=root/rel;f.parent.mkdir(parents=True,exist_ok=True);f.write_text('PRIVATE')
            with patch.object(ws,'TEMPLATE_BLOB',ws.blob_hash(template)):
                export(root,out)
                with self.assertRaises(ValueError):export(root,out)
            with zipfile.ZipFile(out) as z:
                names=set(z.namelist());self.assertNotIn('config.yaml',names);self.assertFalse(any(n.startswith(('credentials/','data/','assets/')) for n in names))
                for name,digest in json.loads(z.read('SHA256_MANIFEST.json')).items():self.assertEqual(hashlib.sha256(z.read(name)).hexdigest(),digest)
    def test_interrupted_erasure_blocks_launch(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'clipforge-alice';self.fixture(root)
            (root/'workspace.erasing').write_text('interrupted')
            with self.assertRaises(ValueError):wa.account_record(root)

if __name__=='__main__':unittest.main(verbosity=2)
