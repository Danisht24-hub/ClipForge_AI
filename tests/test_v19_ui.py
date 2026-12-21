"""Presentation and desktop launcher regression checks. Never contacts Google or live profiles."""
import os
from html.parser import HTMLParser
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import json
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline.ui_theme import master_page, auth_page, STUDIO_CSS
from pipeline.workspace_auth import WorkspaceAuth,new_account,ACCOUNT_FILE
from pipeline.dashboard_ux import CSS,decorate
from pipeline.workspace_management import SetupSession
from pipeline.workspace_setup import REQUIRED
from clipforge_desktop import workspace_choices,account_command,port_number,original_master_command

class Forms(HTMLParser):
    def __init__(self,html):
        super().__init__(); self.fields=[];self.feed(html)
    def handle_starttag(self,tag,attrs):
        if tag in ('form','input','button','select','textarea'):self.fields.append((tag,attrs))

FIXTURE='''<!doctype html><html><body><div class="cf-master-grid"><section data-profile="alpha"><form method="post"><input name="token" type="hidden" value="fixture"><input name="action" value="pause"><button>Pause</button></form></section></div><section id="cf-source-transfer"><h2>Transfer sources</h2></section><section><h2>Add an independent channel</h2><form method="post"><input name="profile"><button>Create profile</button></form></section></body></html>'''

class UI(unittest.TestCase):
    def test_master_structure_and_forms(self):
        page=master_page(FIXTURE)
        self.assertEqual(Forms(FIXTURE).fields,Forms(page).fields)
        for name in ('cf-channels','cf-source-transfer','cf-add-channel'):
            self.assertIn(f'href="#{name}"',page);self.assertEqual(page.count(f'id="{name}"'),1)
        self.assertIn('<section data-profile="alpha">',page)
    def test_shared_skin(self):
        self.assertIn(STUDIO_CSS,CSS)
        for path in ('/','/studio','/automation-setup','/studio-editor'):
            body=decorate(FIXTURE,SimpleNamespace(channel='test',master_url='http://127.0.0.1:8772'),path)
            self.assertIn('Creator Studio',body);self.assertIn(STUDIO_CSS,body)
            self.assertEqual(Forms(FIXTURE).fields,Forms(body).fields)
        self.assertIn('pipeline/ui_theme.py',REQUIRED)
    def test_auth_and_setup(self):
        gate=WorkspaceAuth(new_account('tester','long-fixture-password','UTC'))
        for logout in (True,False):
            html=gate.page(logout=logout)
            self.assertIn('cf-auth-brand',html);self.assertIn('name="csrf"',html)
            self.assertIn('action="/logout"' if logout else 'action="/login"',html)
        with tempfile.TemporaryDirectory() as td:
            session=SetupSession(Path(td),Path(td))
            raw=session.page(); html=auth_page(raw)
            self.assertEqual(Forms(raw).fields,Forms(html).fields)
            self.assertNotIn(session.code,html)
            self.assertIn('cf-auth-footer',html)
    def test_desktop_commands(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); parent=root/'private space';parent.mkdir();work=parent/'clipforge-alice';work.mkdir()
            for name in ('clipforge.py','pipeline/master_dashboard.py','pipeline/workspace_auth.py','config.example.yaml'):
                f=work/name;f.parent.mkdir(exist_ok=True);f.write_text('# fixture')
            (work/ACCOUNT_FILE).write_text(json.dumps(new_account('alice','fixture-password-123','UTC')))
            (parent/'clipforge-invalid').mkdir()
            self.assertEqual(workspace_choices(parent),[('alice',work,'UTC')])
            cmd=account_command(root,'launch',workspace=work,port=8872)
            self.assertEqual(cmd[-4:],['--workspace',str(work),'--port','8872'])
            cmd=account_command(root,'register',parent=parent,port=8873)
            self.assertIn(str(parent),cmd);self.assertIn('--open-browser',cmd)
            self.assertEqual(account_command(root,'change-password',workspace=work)[-2:],['--workspace',str(work)])
            for invalid in (8772,8871,80,'bad',True):
                with self.assertRaises(ValueError):port_number(invalid)
            with self.assertRaises(ValueError):account_command(root,'launch',workspace=parent/'clipforge-invalid')

    def test_original_project_command(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); (root/'clipforge.py').write_text('# fixture'); (root/'config.yaml').write_text('{}')
            py=root/'.venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python');py.parent.mkdir(parents=True);py.write_text('# fixture')
            cmd=original_master_command(root)
            self.assertEqual(cmd,[str(py),'-u',str(root/'clipforge.py'),'master','--port','8772','--autostart'])
            for marker in ('CLIPFORGE_LOCAL_ONLY.txt','workspace.account.json'):
                (root/marker).write_text('fixture')
                with self.assertRaises(ValueError):original_master_command(root)
                (root/marker).unlink()
            (root/'config.yaml').unlink()
            with self.assertRaises(ValueError):original_master_command(root)

    def test_desktop_error_console_retained_only_on_failure(self):
        from unittest.mock import patch
        from clipforge_accounts import run_cli
        with patch('clipforge_accounts.main',return_value=1),patch('clipforge_accounts.sys.stdin.isatty',return_value=True),patch.dict(os.environ,{'CLIPFORGE_DESKTOP_KEEP_CONSOLE':'1'}),patch('builtins.input',return_value='') as confirm:
            self.assertEqual(run_cli(),1);confirm.assert_called_once()
        with patch('clipforge_accounts.main',return_value=0),patch.dict(os.environ,{'CLIPFORGE_DESKTOP_KEEP_CONSOLE':'1'}),patch('builtins.input') as confirm:
            self.assertEqual(run_cli(),0);confirm.assert_not_called()
        with patch('clipforge_accounts.main',return_value=1),patch.dict(os.environ,{'CLIPFORGE_DESKTOP_KEEP_CONSOLE':'0'}),patch('builtins.input') as confirm:
            self.assertEqual(run_cli(),1);confirm.assert_not_called()

@unittest.skipUnless('--browser' in sys.argv,'optional Chromium layout checks; use --browser')
class Browser(unittest.TestCase):
    def test_responsive_pages(self):
        try:from playwright.sync_api import sync_playwright
        except ImportError:self.skipTest('Playwright unavailable')
        binary=shutil.which('chromium') or shutil.which('chromium-browser')
        if not binary:self.skipTest('Chromium unavailable')
        gate=WorkspaceAuth(new_account('tester','long-fixture-password','UTC'))
        # Browser-render real auth pages and presentation fixture with the actual combined CSS.
        page_html=master_page(FIXTURE.replace('<body>','<style>'+CSS+'</style><body>',1))
        with tempfile.TemporaryDirectory() as td:
            setup=auth_page(SetupSession(Path(td),Path(td)).page())
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=binary,args=['--no-sandbox'])
            try:
                for width in (390,1280):
                    page=browser.new_page(viewport={'width':width,'height':850})
                    for html in (page_html,gate.page(),setup):
                        page.set_content(html)
                        self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'),width+2)
                        for btn in page.locator('button').all():self.assertGreaterEqual(btn.bounding_box()['height'],40)
                    page.close()
            finally:browser.close()

if __name__=='__main__':unittest.main(argv=[sys.argv[0]],verbosity=2)
