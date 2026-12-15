"""Offline dashboard action transport and optional browser checks; never opens real queues or OAuth."""
import ast
import sys
import hmac
import json
import logging
import signal
import socket
import tempfile
import threading
import time
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]

def source(name):
    return ast.parse((ROOT/'pipeline'/name).read_text(encoding='utf-8'))

def literal(tree, name):
    return next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t,ast.Name) and t.id==name for t in n.targets))

JS = literal(source('dashboard_ux.py'), 'ACTION_JS')

class FixtureMaster:
    # This legacy transport fixture models the existing unmanaged installation.
    # Authenticated workspaces are exercised separately by test_v17_workspaces.py.
    workspace_auth=None
    token='fixture-token'
    message=''
    calls=[]
    created=False
    def __init__(self,root,port): pass
    def status(self): return {}
    def close(self): pass
    def action(self,raw):
        self.calls.append(raw.copy())
        if raw['action']=='resume' and raw.get('confirm')!='yes': raise ValueError('Explicit confirmation required')
        if raw['action']=='create': self.created=True
        return 'Recorded: '+raw['action']
    def page(self):
        return '''<!doctype html><meta charset="utf-8"><body><script src="/dashboard-actions.js" defer></script>
        <p id="cf-action-result">'''+self.message+'''</p><div style="height:1300px"></div>
        <div class="cf-master-grid"><section data-profile="fixture"><details id="calendar"><summary>Calendar</summary><p>Upcoming schedule</p></details>
        <form method="post"><input name="token" value="fixture-token" type="hidden"><input name="action" value="pause" type="hidden"><button id="pause">Pause</button></form>
        <form method="post"><input name="token" value="fixture-token" type="hidden"><input name="action" value="resume" type="hidden"><label><input name="confirm" value="yes" type="checkbox">Reviewed</label><button id="resume">Resume</button></form>
        </section>'''+('<section data-profile="created" style="height:450px"><h2>New profile</h2></section>' if self.created else '')+'''</div><section><h2>Add channel</h2><form method="post"><input name="token" value="fixture-token" type="hidden"><input name="action" value="create" type="hidden"><button id="create">Create</button></form></section><div style="height:800px"></div></body>'''

class CapturedServer(ThreadingHTTPServer):
    ready=threading.Event(); instance=None
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs); type(self).instance=self; type(self).ready.set()

def start_master(root):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
    fn=next(n for n in source('master_dashboard.py').body if isinstance(n,ast.FunctionDef) and n.name=='serve')
    namespace=dict(globals(),Master=FixtureMaster,ThreadingHTTPServer=CapturedServer,ApplicationLock=lambda _:nullcontext(),ACTION_JS=JS,MASTER_JS='')
    exec(compile(ast.Module(body=[fn],type_ignores=[]),'<actual master serve>','exec'),namespace)
    thread=threading.Thread(target=namespace['serve'],args=(root,port),daemon=True)
    thread.start(); assert CapturedServer.ready.wait(5)
    return f'http://127.0.0.1:{port}',thread

def http_checks(url):
    def post(action,token='fixture-token',origin=None,ajax=True,**extra):
        headers={'Origin':origin or url}
        if ajax: headers['X-ClipForge-Action']='1'
        req=Request(url+'/',data=urlencode(dict(action=action,token=token,**extra)).encode(),headers=headers)
        try: return urlopen(req,timeout=5)
        except HTTPError as exc: return exc
    with urlopen(url+'/dashboard-actions.js') as r: assert r.read().decode()==JS
    with post('pause') as r: assert r.status==200 and json.load(r)=={'ok':True,'message':'Recorded: pause'}
    with post('resume') as r: assert r.status==400 and json.load(r)['ok'] is False
    n=len(FixtureMaster.calls)
    with post('pause',token='wrong') as r: assert r.status==403
    with post('pause',origin='https://example.invalid') as r: assert r.status==403
    assert len(FixtureMaster.calls)==n
    with post('pause',ajax=False) as r: assert r.status==200 and 'Recorded: pause' in r.read().decode()
    print('PASS: real Master HTTP handler, JSON success/refusal, token and origin checks, native redirect fallback')

def browser_checks(url):
    try: from playwright.sync_api import sync_playwright
    except ImportError:
        print('SKIP: optional browser test (Playwright not installed)'); return
    import shutil
    binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:
        print('SKIP: optional browser test (Chromium not on PATH)'); return
    # Real Chromium DOM and layout, with deterministic mocked HTTP responses.
    # Actual Master HTTP transport is independently exercised by http_checks.
    def install(page, html, path, responses):
        page.set_content(html.replace('<script src="/dashboard-actions.js" defer></script>',''))
        page.evaluate("""responses=>{window.calls=[];window.responses=responses;window.fetch=async(url,opts)=>{window.calls.push({url,body:opts.body.toString()});const r=responses.shift();if(!r)throw Error('Unexpected request');return new Response(r.body,{status:r.status,headers:{'Content-Type':r.type}});}}""",responses)
        # about:blank cannot use the local HTTP origin. Replace ONLY the location
        # initializer; all event handling, DOM updates and scroll logic are real.
        page.evaluate(JS.replace('new URL(location.href)', 'new URL('+json.dumps(url+path)+')',1))
    def response(body,status=200,kind='text/html'):return dict(body=body,status=status,type=kind)
    def top(page,selector):return page.locator(selector).evaluate('(el)=>el.getBoundingClientRect().top')
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=binary,args=['--no-sandbox'])
        page=browser.new_page(viewport={'width':1000,'height':700});errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        fixture=FixtureMaster(None,0); fixture.created=False; fixture.message=''; initial=fixture.page();fixture.created=True;fixture.message='Recorded: create';created=fixture.page()
        install(page,initial,'/',[response(json.dumps({'ok':True,'message':'Recorded: pause'}),kind='application/json'),response(json.dumps({'ok':False,'message':'Action refused: Explicit confirmation required'}),400,'application/json'),response(created)])
        page.locator('#calendar summary').click();page.locator('#pause').scroll_into_view_if_needed();y=page.evaluate('scrollY')
        page.locator('#pause').click();page.locator('#cf-action-toast').get_by_text('Recorded: pause').wait_for()
        assert abs(page.evaluate('scrollY')-y)<4 and page.evaluate('calls.length')==1
        assert page.locator('#calendar').evaluate('(el)=>el.open')
        page.locator('#resume').click();page.locator('#cf-action-toast').get_by_text('Action refused: Explicit confirmation required').wait_for();assert page.locator('#cf-action-toast').get_attribute('role')=='alert'
        # Simulate live status expanding content above a visible action.
        page.locator('#resume').scroll_into_view_if_needed();before=top(page,'#resume')
        page.evaluate("""()=>{document.querySelector('#resume').focus({preventScroll:true});window.ClipForgeViewport.preserve(()=>{document.querySelector('#calendar p').style.height='420px';});}""")
        assert abs(top(page,'#resume')-before)<6
        page.locator('#create').scroll_into_view_if_needed();before=top(page,'#create');page.locator('#create').click();page.locator('#cf-action-toast').get_by_text('Recorded: create').wait_for()
        assert page.locator('[data-profile=created]').count()==1 and abs(top(page,'#create')-before)<6
        assert page.locator('#calendar').evaluate('(el)=>el.open') and page.evaluate('calls.length')==3
        assert not errors,errors;page.close()
        # Lifecycle actions reconcile just the affected profile cards.
        page=browser.new_page(viewport={'width':1000,'height':700});errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        def lifecycle_page(state,msg):
            form=lambda action: '<form method="post"><input type="hidden" name="action" value="'+action+'"><input type="hidden" name="profile" value="target"><button id="'+action+'">'+action+'</button></form>'
            target='' if state=='deleted' else '<section data-profile="target"'+(' data-lifecycle="Archived"' if state=='archived' else '')+'>'+ (form('restore')+form('delete') if state=='archived' else form('archive'))+'</section>'
            return '<body><p id="cf-action-result">'+msg+'</p><div style="height:1300px"></div><div class="cf-master-grid"><section data-profile="other"><details id="other-details" open><summary>Keep</summary><input id="draft" value="original"></details></section>'+target+'</div><div style="height:800px"></div></body>'
        install(page,lifecycle_page('active','Ready'),'/',[response(lifecycle_page('archived','Archived target')),response(lifecycle_page('active','Restored target')),response(lifecycle_page('archived','Archived target')),response(lifecycle_page('deleted','Deleted target'))])
        page.locator('#draft').fill('unsaved');page.locator('#archive').scroll_into_view_if_needed()
        before=top(page,'#archive');page.locator('#archive').click();page.locator('#cf-action-toast').get_by_text('Archived target').wait_for()
        assert page.locator('[data-profile=target]').get_attribute('data-lifecycle')=='Archived'
        assert page.locator('#draft').input_value()=='unsaved' and abs(top(page,'#restore')-before)<8
        page.locator('#restore').click();page.locator('#cf-action-toast').get_by_text('Restored target').wait_for();assert page.locator('#archive').count()==1
        page.locator('#archive').click();page.locator('#cf-action-toast').get_by_text('Archived target').wait_for()
        page.once('dialog',lambda dialog:dialog.dismiss());page.locator('#delete').click();assert page.evaluate('calls.length')==3
        page.once('dialog',lambda dialog:dialog.accept());page.locator('#delete').click();page.locator('#cf-action-toast').get_by_text('Deleted target').wait_for()
        assert page.locator('[data-profile=target]').count()==0 and page.locator('#draft').input_value()=='unsaved' and page.evaluate('calls.length')==4
        assert not errors,errors;page.close()
        # Review page: actual POST + HTML redirect result without navigation.
        page=browser.new_page(viewport={'width':1000,'height':700});errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        review='''<body><p class="note">Old</p><section><h2>Above</h2><div style="height:1300px"></div></section><section><h2>Clip review</h2><table><tr data-clip-row="11"><td id="status">pending_review</td><td><form method="post" action="/action"><input type="hidden" name="action" value="approve"><input type="hidden" name="id" value="11"><button id="approve">Approve</button></form></td></tr><tr data-clip-row="12"><td><form method="post" action="/action"><input type="hidden" name="action" value="reject"><input type="hidden" name="id" value="12"><button>Reject</button></form></td></tr></table></section><div style="height:800px"></div></body>'''
        after=review.replace('Old','Clip approved.').replace('pending_review','approved').replace('1300px','1650px')
        install(page,review,'/',[response(after)])
        page.locator('#approve').scroll_into_view_if_needed();before=top(page,'#approve');page.locator('#approve').click();page.locator('#cf-action-toast').get_by_text('Clip approved.').wait_for()
        assert page.locator('#status').inner_text()=='approved' and abs(top(page,'#approve')-before)<6 and page.evaluate('calls.length')==1
        assert not errors,errors;page.close()
        # Settings: unrelated unsaved fields survive a save; changed section is refreshed.
        page=browser.new_page(viewport={'width':1000,'height':700});errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        setup='''<body><p class="cf-notice">Old</p><section id="destination"><h2>Destination</h2><form method="post" action="/automation-setup"><input name="description" value="old"><button>Save</button></form><div style="height:1300px"></div></section><section id="storage"><h2>Storage</h2><form method="post" action="/automation-setup"><input type="hidden" name="action" value="save_lifecycle"><input name="budget" value="30"><button id="save">Save</button></form><p id="summary">Old budget</p></section><div style="height:800px"></div></body>'''
        after=setup.replace('>Old<','>Saved<').replace('Old budget','New budget').replace('value="30"','value="25"')
        install(page,setup,'/automation-setup',[response(after)])
        page.locator('[name=description]').fill('unsaved draft');page.locator('#save').scroll_into_view_if_needed();before=top(page,'#save');page.locator('#save').click();page.locator('#cf-action-toast').get_by_text('Saved').wait_for()
        assert page.locator('[name=description]').input_value()=='unsaved draft' and page.locator('#summary').inner_text()=='New budget'
        assert abs(top(page,'#save')-before)<6 and page.evaluate('calls.length')==1 and not errors,errors
        browser.close()
    print('PASS: real Chromium layout with mocked responses: Master actions, refusal, channel creation, archive/restore/delete, live resize, clip review, settings and scroll preservation')

def main():
    with tempfile.TemporaryDirectory() as tmp:
        url,thread=start_master(Path(tmp))
        try:
            http_checks(url)
            if "--browser" in sys.argv: browser_checks(url)
            else: print("SKIP: optional browser checks (use --browser with Playwright and Chromium)")
        finally: CapturedServer.instance.shutdown(); thread.join(10)
if __name__=='__main__': main()
