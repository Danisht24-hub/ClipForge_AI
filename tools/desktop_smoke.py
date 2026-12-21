"""Exercise real isolated desktop accounts and local HTTP handlers. No uploads."""
import argparse
from contextlib import ExitStack
import http.client
import importlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline.workspace_setup import provision
from pipeline.workspace_auth import account_record


def require(condition,label):
    if not condition: raise RuntimeError(label)


def request(port,path,method='GET',fields=None,cookie=None):
    headers={};body=None
    if fields is not None:
        body=urlencode(fields);headers.update({'Content-Type':'application/x-www-form-urlencoded','Origin':f'http://127.0.0.1:{port}'})
    if cookie:headers['Cookie']=cookie
    c=http.client.HTTPConnection('127.0.0.1',port,timeout=8)
    try:
        c.request(method,path,body,headers);r=c.getresponse()
        return r.status,dict(r.getheaders()),r.read(2*1024*1024).decode('utf-8',errors='replace')
    finally:c.close()


def free_pair():
    # Reserve adjacent ports during selection because Master allocates one
    # extra loopback port per profile. A process collision fails the smoke test.
    for _ in range(20):
        with socket.socket() as a, socket.socket() as b:
            a.bind(('127.0.0.1',0));port=a.getsockname()[1]
            if not 1024<=port<64999 or port in (8772,8871,8872):continue
            try:b.bind(('127.0.0.1',port+1))
            except OSError:continue
            return port
    raise RuntimeError('No adjacent loopback ports available for fixtures')


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:proc.wait(timeout=10)
        except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=5)


def start(path,port,stack):
    log=stack.enter_context((path/'smoke-server.log').open('w',encoding='utf-8'))
    proc=subprocess.Popen([sys.executable,str(path/'clipforge.py'),'master','--port',str(port)],cwd=path,
                          env=dict(os.environ,PYTHONPATH=str(path),PYTHONUTF8='1',PYTHONNOUSERSITE='1'),stdout=log,stderr=subprocess.STDOUT)
    stack.callback(stop,proc)
    deadline=time.monotonic()+40
    while time.monotonic()<deadline:
        require(proc.poll() is None,'Fixture Master exited before startup')
        try:
            result=request(port,'/')
            require(result[0]==303 and result[1].get('Location')=='/login','Expected authenticated Master redirect')
            return
        except (OSError,http.client.HTTPException): time.sleep(.15)
    raise RuntimeError('Fixture Master startup timed out')


def login(port,password):
    require(request(port,'/api/master-status')[0]==401,'Protected status exposed without login')
    status,_,body=request(port,'/login');require(status==200,'Login page unavailable')
    nonce=re.search(r'name="csrf" value="([^"]+)"',body)
    require(nonce is not None,'Login CSRF unavailable')
    require(request(port,'/login','POST',{'csrf':'bad','password':password})[0]==403,'Invalid CSRF accepted')
    status,h,_=request(port,'/login','POST',{'csrf':nonce[1],'password':password})
    require(status==303 and 'Set-Cookie' in h,'Fixture login refused')
    cookie=h['Set-Cookie'].split(';',1)[0]
    require('HttpOnly' in h['Set-Cookie'] and 'SameSite=Strict' in h['Set-Cookie'],'Missing session cookie restrictions')
    require(request(port,'/api/master-status',cookie=cookie)[0]==200,'Authenticated status unavailable')
    return cookie,nonce[1]


def smoke(root,require_exe=False):
    if (root/'SHA256_MANIFEST.json').is_file():
        from tools.verify_release_manifest import verify
        files=verify(root)
    else:files=None
    from clipforge_accounts import doctor
    require(doctor(),'Missing runtime dependencies')
    for name in ('cv2','numpy','soundfile','faster_whisper','ctranslate2','googleapiclient.discovery','yaml','PIL.Image','python_multipart'):
        importlib.import_module(name)
    for name in ('ffmpeg','ffprobe'):
        subprocess.run([name,'-version'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=20)
    if os.name=='nt':
        import tkinter
        require(tkinter.TkVersion>=8.6,'Tk 8.6+ required for launcher')
    if require_exe:
        require(os.name=='nt','Native Windows environment required for executable test')
        exe=root/'ClipForge.exe';require(exe.is_file(),'Executable not built')
        subprocess.run([str(exe),'--self-test'],cwd=root,check=True,timeout=15)
    with tempfile.TemporaryDirectory(prefix='clipforge-smoke-') as folder:
        fixture=Path(folder)/'video.mp4'
        subprocess.run(['ffmpeg','-nostdin','-v','error','-y','-f','lavfi','-i','testsrc2=size=160x90:rate=5','-t','1','-c:v','libx264','-threads','1',str(fixture)],check=True,timeout=25)
        import cv2
        cap=cv2.VideoCapture(str(fixture))
        try:require(cap.read()[0],'OpenCV could not decode an FFmpeg fixture')
        finally:cap.release()
        parent=Path(folder)/'accounts';parent.mkdir()
        a_pw=secrets.token_urlsafe(20);b_pw=secrets.token_urlsafe(20)
        # Disposable fixture accounts only. Production provisioning retains its
        # 20 GiB storage preflight; this test has no actual media workload.
        a=provision(root,parent,'testalice',a_pw,'UTC',min_free_bytes=0)
        b=provision(root,parent,'testbob',b_pw,'Asia/Kolkata',min_free_bytes=0)
        require(account_record(a)['workspace_id']!=account_record(b)['workspace_id'],'Account IDs collide')
        require(not (a/'config.yaml').exists() and not (b/'config.yaml').exists(),'Unexpected copied live configuration')
        require(not any((a/'credentials').iterdir()) and not any((b/'credentials').iterdir()),'Unexpected copied credentials')
        with ExitStack() as stack:
            p=free_pair();start(a,p,stack);ca,na=login(p,a_pw)
            status,_,page=request(p,'/',cookie=ca);require(status==200 and 'testalice' in page,'Wrong workspace page')
            token=re.search(r'name="token" value="([^"]+)"',page);require(token is not None,'Missing Master action token')
            # Register a fake destination only in the isolated account. No
            # credentials, consent, remote checks or worker starts are performed.
            status,_,_=request(p,'/','POST',{'token':token[1],'action':'create','profile':'testchannel','channel':'UC'+'a'*22,'niche':'mixed'},cookie=ca)
            require(status==303,'Channel creation failed')
            status,_,data=request(p,'/api/master-status',cookie=ca)
            require(status==200 and 'testchannel' in json.loads(data),'Fixture channel not created')
            profile=a/'data/profiles/testchannel/config.yaml'
            require(profile.is_file(),'Fixture configuration missing')
            from pipeline.channel_lifecycle import read_config
            cfg=read_config(profile)
            require(cfg.get('source_acquisition')=='local_only' and cfg.get('privacy_consent_required') is True and cfg.get('editing_v12',{}).get('pause_uploads') is True,'New workspace must enforce local-only and explicit upload consent')
            require(request(p+1,'/api/status')[0]==401,'Channel handler exposed without login')
            # Bob has a separate Master, password, session and workspace.
            pp=free_pair();start(b,pp,stack);cb,nb=login(pp,b_pw)
            require(request(pp,'/api/master-status',cookie=ca)[0]==401,'Cross-account session accepted')
            require(request(p,'/api/master-status',cookie=cb)[0]==401,'Cross-account session accepted')
            status,_,data=request(pp,'/api/master-status',cookie=cb)
            require(status==200 and json.loads(data)=={},'Cross-account profile visibility detected')
            require(not any((b/'data/profiles').iterdir()),'Cross-account profile storage detected')
            require(request(p,'/logout','POST',{'csrf':na},cookie=ca)[0]==303,'Logout failed')
            require(request(p,'/api/master-status',cookie=ca)[0]==401,'Logged-out session remained valid')
            # Wrong-password rejection on the already signed-out fixture.
            status,_,_=request(p,'/login','POST',{'csrf':na,'password':'incorrect-fixture-password'})
            require(status==401,'Wrong password accepted')
        # The servers are stopped before a new Master is launched. Ensure the
        # data persists and even a non-logged-out cookie dies across restart.
        with ExitStack() as restart:
            start(b,pp,restart)
            require(request(pp,'/api/master-status',cookie=cb)[0]==401,'Session survived a Master restart')
            login(pp,b_pw)
            start(a,p,restart)
            fresh,_=login(p,a_pw)
            status,_,data=request(p,'/api/master-status',cookie=fresh)
            require(status==200 and 'testchannel' in json.loads(data),'Channel did not persist across restart')
    return {'candidate_manifest_files':files,'platform':sys.platform,'exe_native_self_test':require_exe,
            'fresh_local_accounts':2,'local_channel_creation':'passed','login_session_and_logout':'passed',
            'wrong_password_rejected':'passed','restart_session_and_channel_persistence':'passed',
            'cross_account_isolation':'passed','local_only_default':'passed','synthetic_video_encode_decode':'passed','live_oauth_or_upload_tested':False}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--require-exe',action='store_true');a=p.parse_args()
    try:print(json.dumps(smoke(ROOT,a.require_exe),indent=2))
    except Exception as exc:print('Desktop smoke test failed:',type(exc).__name__,str(exc),file=sys.stderr);raise SystemExit(1)
