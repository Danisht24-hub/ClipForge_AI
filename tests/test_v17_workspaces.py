"""Offline account, storage and real loopback HTTP regression. Never contacts Google."""
import contextlib
import hashlib
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pipeline import workspace_auth as wa
from pipeline import workspace_setup as ws

PASSWORD = 'fixture-passphrase-2026'


class AccountTests(unittest.TestCase):
    def test_password_and_sessions(self):
        now = [100.0]
        rec = wa.new_account('alice', PASSWORD, 'UTC')
        other = wa.new_account('bob', PASSWORD, 'Asia/Kolkata')
        self.assertNotEqual(rec['salt'], other['salt'])
        self.assertNotEqual(rec['password_hash'], other['password_hash'])
        self.assertNotIn(PASSWORD, json.dumps(rec))
        a = wa.WorkspaceAuth(rec, clock=lambda: now[0]); b = wa.WorkspaceAuth(other)
        self.assertIsNone(a.login('incorrect-password'))
        self.assertIsNone(a.login(PASSWORD))  # cooldown applies even to correct password
        now[0] += 3
        token = a.login(PASSWORD)
        self.assertTrue(token)
        headers = {'Cookie': a.cookie_name + '=' + token}
        self.assertTrue(a.authenticated(headers))
        self.assertFalse(b.authenticated(headers))
        self.assertFalse(a.authenticated({'Cookie': a.cookie_name + '=invalid'}))
        self.assertFalse(wa.WorkspaceAuth(rec).authenticated(headers))  # restart invalidates sessions
        self.assertIn('HttpOnly', a.cookie_header(token)); self.assertIn('SameSite=Strict', a.cookie_header(token))
        a.logout(headers); self.assertFalse(a.authenticated(headers))
        token = a.login(PASSWORD); headers = {'Cookie': a.cookie_name+'='+token}
        now[0] += wa.SESSION_SECONDS
        self.assertFalse(a.authenticated(headers))

    def test_reject_ambiguous_auth_forms(self):
        from email.message import Message
        from io import BytesIO
        gate = wa.WorkspaceAuth(wa.new_account('alice', PASSWORD, 'UTC'))
        body = urlencode(dict(csrf=gate.nonce, password=PASSWORD)).encode()
        for extra, value in [('Origin', 'https://example.invalid'), ('Content-Length', '3'),
                             ('Content-Type', 'text/html'), ('Transfer-Encoding', 'chunked')]:
            headers = Message()
            headers['Origin'] = 'http://127.0.0.1:8872'
            headers['Content-Length'] = str(len(body))
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
            headers[extra] = value
            with self.assertRaises(ValueError):
                gate.read_form(SimpleNamespace(headers=headers, path='/login', rfile=BytesIO(body)),8872)

    def test_invalid_inputs(self):
        for name in ('../escape', 'A', 'x/y', 'one two'):
            with self.assertRaises(ValueError): wa.new_account(name, PASSWORD, 'UTC')
        with self.assertRaises(ValueError): wa.new_account('alice','short','UTC')
        with self.assertRaises(ValueError): wa.zone('Not/AZone')
        with tempfile.TemporaryDirectory() as td:
            p = Path(td); (p/wa.ACCOUNT_FILE).write_text('{}', encoding='utf-8')
            with self.assertRaises(ValueError): wa.account_record(p)

    def test_provisioning_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td); source = base/'installed'; source.mkdir(); parent = base/'users'; parent.mkdir()
            template = b'paths:\n  raw: data/raw\n  clips: output/clips\nyoutube:\n  token_path: credentials/token.json\n'
            for rel in ws.REQUIRED:
                p = source/rel; p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(template if rel=='config.example.yaml' else b'# fixture\n')
            for rel in ('credentials/token.json','config.yaml','data/private.mp4','assets/cliprush_watermark.png','database/private.db','automation_storage_audit_complete.json'):
                p = source/rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_text('PRIVATE',encoding='utf-8')
            with patch.object(ws,'TEMPLATE_BLOB',ws.blob_hash(template)):
                a = ws.provision(source,parent,'alice',PASSWORD,'UTC',min_free_bytes=0)
                b = ws.provision(source,parent,'bob',PASSWORD,'Asia/Kolkata',min_free_bytes=0)
                self.assertTrue((a/wa.ACCOUNT_FILE).is_file())
                self.assertNotEqual(wa.account_record(a)['workspace_id'],wa.account_record(b)['workspace_id'])
                for rel in ('credentials/token.json','config.yaml','data/private.mp4','assets/cliprush_watermark.png','database/private.db','automation_storage_audit_complete.json'):
                    self.assertFalse((a/rel).exists()); self.assertEqual((source/rel).read_text(),'PRIVATE')
                self.assertEqual(list((a/'data/profiles').iterdir()), [])
                with self.assertRaises(ValueError): ws.provision(source,parent,'alice',PASSWORD,'UTC',min_free_bytes=0)
                with self.assertRaises(ValueError): ws.provision(source,source,'newuser',PASSWORD,'UTC',min_free_bytes=0)
                with self.assertRaises(ValueError): ws.provision(source,parent,'nospace',PASSWORD,'UTC',min_free_bytes=10**30)
                with self.assertRaises(ValueError): wa.inside(a,b/'credentials/token.json')
                with self.assertRaises(ValueError): wa.inside(a,'../bob/credentials/token.json')
                with self.assertRaises(ValueError): wa.validate_config_paths(a,{'youtube':{'token_path':str(b/'credentials/token.json')}})
                bad = a/'data/profiles/config.yaml'; bad.write_text('source_acquisition: legacy_development\n',encoding='utf-8')
                with self.assertRaises(ValueError): wa.validate_profiles(a,{'bad':bad})
                bad.write_text('source_acquisition: local_only\nprivacy_consent_required: true\nsource_monitor:\n  enabled: false\n',encoding='utf-8')
                with self.assertRaisesRegex(ValueError,'identity mismatch'): wa.validate_profiles(a,{'good':bad})
                bad.write_text(bad.read_text(encoding='utf-8')+'publishing:\n  channel_id: good\n',encoding='utf-8')
                wa.validate_profiles(a,{'good':bad})
                # A modified example is not copied, even if it is syntactically valid YAML.
                (source/'config.example.yaml').write_text('youtube:\n  token_path: ../outside.json\n',encoding='utf-8')
                with self.assertRaises(ValueError): ws.provision(source,parent,'modified',PASSWORD,'UTC',min_free_bytes=0)
                self.assertFalse((parent/'clipforge-modified').exists())

    def test_link_rejection(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); (root/'actual').mkdir(); link=root/'link'
            try: link.symlink_to(root/'actual',target_is_directory=True)
            except (OSError,NotImplementedError): self.skipTest('Symlink creation unavailable on this platform')
            with self.assertRaises(ValueError): wa.inside(root,link/'token.json')


def request(port, path, method='GET', headers=None, fields=None):
    h = dict(headers or {}); body = None
    if fields is not None:
        body = urlencode(fields)
        h['Content-Type'] = 'application/x-www-form-urlencoded'
    c = http.client.HTTPConnection('127.0.0.1',port,timeout=5)
    try:
        c.request(method,path,body,h); r=c.getresponse()
        return r.status, dict(r.getheaders()), r.read().decode('utf-8',errors='replace')
    finally: c.close()


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0)); return s.getsockname()[1]


@unittest.skipIf(os.environ.get('CLIPFORGE_UNIT_ONLY')=='1','Source-only development check; full integration required in installed project')
class HttpTests(unittest.TestCase):
    def test_master_http(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); (root/'data').mkdir()
            rec = wa.new_account('alice',PASSWORD,'UTC')
            (root/wa.ACCOUNT_FILE).write_text(json.dumps(rec),encoding='utf-8')
            port=free_port()
            env=dict(os.environ,PYTHONPATH=str(ROOT),PYTHONUTF8='1')
            code='from pipeline.master_dashboard import serve; import sys; serve(sys.argv[1],int(sys.argv[2]))'
            proc=subprocess.Popen([sys.executable,'-c',code,str(root),str(port)],cwd=root,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
            try:
                end=time.monotonic()+20
                while True:
                    if proc.poll() is not None: self.fail('Master exited: '+proc.communicate()[0][-2000:])
                    try: first=request(port,'/'); break
                    except (OSError,http.client.HTTPException):
                        if time.monotonic()>end: self.fail('Master failed to start')
                        time.sleep(.1)
                self.assertEqual(first[0],303); self.assertEqual(first[1]['Location'],'/login')
                self.assertEqual(request(port,'/api/master-status')[0],401)
                self.assertEqual(request(port,'/','POST',fields={'action':'stop_all'})[0],401)
                self.assertEqual(request(port,'/login',headers={'Host':'untrusted.example'})[0],403)
                status,_,page=request(port,'/login'); self.assertEqual(status,200)
                nonce=re.search(r'name="csrf" value="([^"]+)"',page).group(1)
                origin={'Origin':f'http://127.0.0.1:{port}'}
                self.assertEqual(request(port,'/login','POST',fields={'csrf':nonce,'password':PASSWORD})[0],403)
                self.assertEqual(request(port,'/login','POST',origin,{'csrf':'bad','password':PASSWORD})[0],403)
                status,headers,_=request(port,'/login','POST',origin,{'csrf':nonce,'password':PASSWORD})
                self.assertEqual(status,303); cookie=headers['Set-Cookie'].split(';',1)[0]
                h={'Cookie':cookie}
                status,_,page=request(port,'/',headers=h); self.assertEqual(status,200)
                self.assertIn('Workspace: <strong>alice</strong>',page)
                self.assertIn('Add an independent channel',page)
                self.assertEqual(request(port,'/api/master-status',headers=h)[0],200)
                self.assertEqual(request(port,'/logout','POST',dict(origin,**h),{'csrf':nonce})[0],303)
                self.assertEqual(request(port,'/api/master-status',headers=h)[0],401)
            finally:
                proc.terminate()
                try: proc.communicate(timeout=15)
                except subprocess.TimeoutExpired: proc.kill(); proc.communicate(timeout=5)

    def test_profile_handler(self):
        from pipeline.dashboard import make_handler
        a=wa.WorkspaceAuth(wa.new_account('alice',PASSWORD,'UTC'))
        b=wa.WorkspaceAuth(wa.new_account('bobby',PASSWORD,'UTC'))
        app=SimpleNamespace(workspace_auth=a,snapshot=lambda:{'safe_fixture':True})
        server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(app)); port=server.server_port
        thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        try:
            for url in ('/','/api/status','/preview?id=1','/studio','/automation-setup','/studio-download?job=bad&clip=0'):
                self.assertEqual(request(port,url)[0],401,url)
            self.assertEqual(request(port,'/action','POST',fields={'action':'start'})[0],401)
            other=b.login(PASSWORD); self.assertEqual(request(port,'/api/status',headers={'Cookie':b.cookie_name+'='+other})[0],401)
            token=a.login(PASSWORD); h={'Cookie':a.cookie_name+'='+token}
            self.assertEqual(request(port,'/api/status',headers=h)[0],200)
            a.logout(h); self.assertEqual(request(port,'/api/status',headers=h)[0],401)
        finally:
            server.shutdown(); server.server_close(); thread.join(5)


if __name__=='__main__': unittest.main(verbosity=2)
