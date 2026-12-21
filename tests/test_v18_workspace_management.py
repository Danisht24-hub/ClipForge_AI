"""Offline tests of browser registration, credential rotation and stopped-workspace safeguards."""
import http.client
import shutil
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import HTTPServer
from urllib.parse import urlencode
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline import workspace_auth as wa, workspace_setup as ws, workspace_management as wm
from pipeline.application_lock import ApplicationLock

PASS='fixture-password-2026'
NEW='fixture-new-password-2026'


def record(root):
    root.mkdir();(root/'data/profiles').mkdir(parents=True)
    for name in ('clipforge.py','pipeline/master_dashboard.py','pipeline/workspace_auth.py','config.example.yaml'):
        p=root/name;p.parent.mkdir(exist_ok=True);p.write_text('# fixture')
    rec=wa.new_account('alice',PASS,'UTC');(root/wa.ACCOUNT_FILE).write_text(json.dumps(rec));return rec


def fixture(source):
    template=b'paths:\n  raw: data/raw\n  clips: output/clips\n'
    for rel in ws.REQUIRED:
        p=source/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(template if rel=='config.example.yaml' else b'# fixture\n')
    (source/'credentials').mkdir();(source/'credentials/token.json').write_text('PRIVATE');return template


class WorkspaceManagement(unittest.TestCase):
    def test_password_timezone_and_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'workspace';original=record(root)
            with self.assertRaises(ValueError):wm.change_account(root,'bad-password',password=NEW)
            self.assertEqual(wa.account_record(root),original)
            wm.change_account(root,PASS,password=NEW,tz='Asia/Kolkata')
            changed=wa.account_record(root)
            self.assertEqual(changed['workspace_id'],original['workspace_id']);self.assertNotEqual(changed['salt'],original['salt'])
            self.assertEqual(changed['timezone'],'Asia/Kolkata');self.assertFalse(wm.verify_password(changed,PASS));self.assertTrue(wm.verify_password(changed,NEW))
            with self.assertRaises(ValueError):wm.change_account(root,password=PASS,reset_confirmation='RESET bob')
            wm.change_account(root,password=PASS,reset_confirmation='RESET alice');self.assertTrue(wm.verify_password(wa.account_record(root),PASS))
            self.assertFalse(list(root.glob('.account-*')))
    def test_running_workspace_blocks_changes(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'workspace';original=record(root)
            for rel in ('data/master.lock','data/shared_processing.lock'):
                with ApplicationLock(root/rel):
                    with self.assertRaises(RuntimeError):wm.change_account(root,PASS,password=NEW)
                self.assertEqual(wa.account_record(root),original)
    def test_one_time_and_expiry(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); now=[10.0];session=wm.SetupSession(root,root,clock=lambda:now[0],ttl=2)
            now[0]=12.0;self.assertTrue(session.closed)
            with self.assertRaises(ValueError):session.register({})
            session=wm.SetupSession(root,root,provisioner=lambda *args:root/'done')
            fields=dict(csrf=session.csrf,code=session.code,name='alice',password=PASS,confirm=PASS,timezone='UTC',private='yes')
            for _ in range(8):
                with self.assertRaises(ValueError):session.register(dict(fields,code='wrong'))
            self.assertTrue(session.closed);self.assertIsNone(session.result)
    def test_real_http_and_provisioning(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);source=root/'source';parent=root/'users';source.mkdir();parent.mkdir();template=fixture(source)
            provisioner=lambda *a:ws.provision(*a,min_free_bytes=0)
            session=wm.SetupSession(source,parent,provisioner=provisioner)
            server=HTTPServer(('127.0.0.1',0),wm.make_handler(session));port=server.server_port
            th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
            def req(method,fields=None,headers=None):
                h=dict(headers or {});body=urlencode(fields) if fields is not None else None
                if body is not None:h['Content-Type']='application/x-www-form-urlencoded'
                con=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
                try:
                    con.request(method,'/',body,h);r=con.getresponse();return r.status,r.read().decode()
                finally:con.close()
            try:
                origin={'Origin':f'http://127.0.0.1:{port}'}
                fields=dict(csrf=session.csrf,code=session.code,name='alice',password=PASS,confirm=PASS,timezone='UTC',private='yes')
                status,page=req('GET');self.assertEqual(status,200);self.assertNotIn(session.code,page)
                self.assertEqual(req('GET',headers={'Host':'bad.example'})[0],403)
                self.assertEqual(req('POST',fields)[0],403)
                self.assertEqual(req('POST',dict(fields,csrf='bad'),origin)[0],400)
                self.assertEqual(req('POST',dict(fields,private='no'),origin)[0],400)
                self.assertEqual(req('POST',dict(fields,name='../evil'),origin)[0],400)
                with patch.object(ws,'TEMPLATE_BLOB',ws.blob_hash(template)):
                    status,page=req('POST',fields,origin);self.assertEqual(status,200);self.assertIn('Workspace created',page)
                self.assertEqual(req('POST',fields,origin)[0],410)
                self.assertFalse((session.result/'credentials/token.json').exists());self.assertEqual((source/'credentials/token.json').read_text(),'PRIVATE')
                self.assertTrue(wm.verify_password(wa.account_record(session.result),PASS))
            finally:server.shutdown();server.server_close();th.join(5)

@unittest.skipUnless('--browser' in sys.argv,'optional real browser registration check')
class BrowserRegistration(unittest.TestCase):
    def test_real_browser_post_origin(self):
        try: from playwright.sync_api import sync_playwright
        except ImportError: self.skipTest('Playwright unavailable')
        binary=shutil.which('chromium') or shutil.which('chromium-browser')
        if not binary:self.skipTest('Chromium unavailable')
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); session=wm.SetupSession(root,root,provisioner=lambda *a:root/'done')
            server=HTTPServer(('127.0.0.1',0),wm.make_handler(session));port=server.server_port
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(executable_path=binary,args=['--no-sandbox'])
                    try:
                        page=browser.new_page(); origins=[]
                        page.on('request',lambda r:origins.append(r.all_headers().get('origin')) if r.method=='POST' else None)
                        page.goto(f'http://127.0.0.1:{port}/')
                        name=page.locator('[name=name]'); self.assertIn('No spaces',page.locator('#workspace-name-help').inner_text())
                        for invalid in ('Abhishek','ab','ab cd','ab@cd','1abc'):
                            name.fill(invalid); self.assertFalse(name.evaluate('(e)=>e.checkValidity()'),invalid)
                        for valid in ('abc','abhishek_kumar','ab-c1'):
                            name.fill(valid);self.assertTrue(name.evaluate('(e)=>e.checkValidity()'),valid)
                        for k,v in {'code':session.code,'name':'alice','password':PASS,'confirm':PASS}.items():page.locator(f'[name={k}]').fill(v)
                        page.locator('[name=private]').check(); page.get_by_role('button',name='Create workspace').click();page.wait_for_load_state()
                        self.assertEqual(origins,[f'http://127.0.0.1:{port}'])
                        self.assertEqual(session.result,root/'done');self.assertIn('Workspace created',page.locator('body').inner_text())
                    finally:browser.close()
            finally:server.shutdown();server.server_close();t.join(5)

if __name__=='__main__':unittest.main(argv=[sys.argv[0]],verbosity=2)
