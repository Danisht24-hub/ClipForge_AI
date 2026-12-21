"""Local-only dashboard; no credentials, session URIs or arbitrary file access."""
import sqlite3
import hmac
import html
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import tempfile
import zipfile
import mimetypes
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import yaml
from pipeline.publishing_queue import PublishingQueue
from pipeline.processing_queue import ProcessingQueue
from pipeline.source_registry import SourceRegistry
from pipeline.orchestrator_state import OrchestratorState
from pipeline.duplicate_intelligence import DuplicateIndex
from pipeline.analytics import PerformanceAnalytics
from pipeline.application_lock import ApplicationLock
from pipeline.process_containment import attach_process, close_process_job


class Dashboard:
    def __init__(self, root, config_path, allow_control=False):
        self.root=Path(root).resolve()
        self.config_path=Path(config_path).resolve()
        self.original=self.config_path.read_bytes()
        self.config=yaml.safe_load(self.original.decode('utf-8-sig'))
        self.pub=self.config.get('publishing',{})
        self.proc=self.config.get('processing',{})
        self.source=self.config.get('source_monitor',{})
        self.orch=self.config.get('orchestrator',{})
        self.channel=self.pub.get('channel_id','default')
        self.queue=PublishingQueue(self.pub.get('database_path','database/publishing_queue.db'))
        self.processing=ProcessingQueue(self.proc.get('database_path','database/processing_queue.db'))
        self.registry=SourceRegistry(self.source.get('database_path','database/source_registry.db'))
        self.index=DuplicateIndex(self.queue.database_path)
        self.analytics=PerformanceAnalytics(self.config)
        self.token=secrets.token_urlsafe(32)
        self.allow_control=allow_control
        self.child=None
        self.launch_id=None
        self.log=None
        self.control_lock=threading.Lock()
        self.message=''
        self._studio=None
        self.preview_roots=tuple(Path(x).resolve() for x in (
            self.config.get('pipeline',{}).get('paths',{}).get('clips','output/clips'),
            self.proc.get('workspace_directory','data/processing'),
            self.pub.get('storage_directory','output/publishing_store')))

    def studio(self):
        with self.control_lock:
            if self._studio is None:
                from pipeline.creator_ui import CreatorUI
                self._studio=CreatorUI(self)
            return self._studio

    def get_clip(self, queue_id):
        c=self.queue.get_clip(queue_id)
        if c is None or c['channel_id']!=self.channel: raise ValueError('Clip not found')
        return c

    def preview(self, queue_id):
        c=self.get_clip(queue_id)
        candidate=Path(c['video_path']).resolve()
        if not candidate.is_file():
            candidate=(Path(self.pub.get('storage_directory','output/publishing_store'))/(c['video_hash']+candidate.suffix.lower())).resolve()
        if (not candidate.is_file() or candidate.suffix.lower()!='.mp4'
                or not any(candidate.is_relative_to(root) for root in self.preview_roots)):
            raise ValueError('Preview unavailable')
        return candidate

    def snapshot(self):
        clips=[c for c in self.queue.get_clips() if c['channel_id']==self.channel]
        ids={c['id'] for c in clips}
        duplicate_info={r['queue_id']:r for r in self.index.list() if r['queue_id'] in ids}
        state=OrchestratorState.read(self.orch.get('state_file','database/orchestrator_state.json')) or {}
        with self.control_lock:
            self._cleanup_exited()
            owned_running=bool(self.child and self.child.poll() is None)
        return {
            'channel':self.channel,'source_counts':self.registry.stats(),
            'processing_counts':self.processing.stats(),
            'publishing_counts':dict(Counter(c['status'] for c in clips)),
            'jobs':[{k:j.get(k) for k in ('id','title','status','attempts','max_attempts','metadata_verified','detector')} for j in self.processing.get_jobs(limit=100)],
            'clips':[dict({k:c.get(k) for k in ('id','title','status','duration','category','youtube_video_id','highlight_score')},duplicate=duplicate_info.get(c['id'])) for c in reversed(clips[-100:])],
            'analytics':[{k:r.get(k) for k in ('queue_id','title','views','likes','comments','observed_at','privacy')} for r in self.analytics.report(self.config)[:100]],
            'recorded_orchestrator_state':state.get('status','unknown'),
            'recorded_at':state.get('updated_at'),
            'services':{k:v.get('status','unknown') for k,v in state.get('services',{}).items()},
            'dashboard_owned_process_running':owned_running,
            'disk_free_gb':round(shutil.disk_usage(self.root).free/1024**3,1),
            'switches':{'processing':self.proc.get('enabled') is True and self.proc.get('auto_process') is True,
                        'automatic_upload':self.pub.get('auto_upload') is True,
                        'duplicate_review':self.config.get('duplicates',{}).get('enabled') is True},
        }

    def _cleanup_exited(self):
        if self.child is not None and self.child.poll() is not None:
            close_process_job(self.child)
            self.child=None
            if self.log: self.log.close(); self.log=None

    def start(self):
        from pipeline.privacy_consent import require
        require(self.config)
        if not self.allow_control: raise ValueError('Process controls are disabled')
        if self.original!=self.config_path.read_bytes(): raise ValueError('Configuration changed; restart dashboard before launching')
        if self.orch.get('enabled') is not True: raise ValueError('Orchestrator is disabled in configuration')
        with self.control_lock:
            self._cleanup_exited()
            if getattr(self,'oauth_running',False) and getattr(self,'oauth_interactive',False): raise ValueError('Finish the Google consent flow before starting automation')
            if self.child: raise ValueError('Dashboard-owned process already running')
            lock=ApplicationLock(self.orch.get('instance_lock','database/orchestrator.lock'))
            if not lock.acquire(): raise ValueError('Another orchestrator is running')
            lock.release()
            log_path=Path(self.orch.get('log_directory','logs/orchestrator'))/'dashboard_launcher.log'
            log_path.parent.mkdir(parents=True,exist_ok=True)
            self.log=log_path.open('a',encoding='utf-8')
            try:
                options={'creationflags':subprocess.CREATE_NEW_PROCESS_GROUP} if os.name=='nt' else {'start_new_session':True}
                self.launch_id=secrets.token_hex(16)
                options['env']=dict(os.environ,CLIPFORGE_MASTER_LAUNCH=self.launch_id,PYTHONUTF8='1',PYTHONIOENCODING='utf-8:backslashreplace')
                self.child=subprocess.Popen([sys.executable,'-u',str(self.root/'orchestrator.py'),'--config',str(self.config_path),'--continuous'],cwd=self.root,stdout=self.log,stderr=subprocess.STDOUT,**options)
                attach_process(self.child)
            except BaseException:
                if self.child and self.child.poll() is None:
                    self.child.kill(); self.child.wait(timeout=30)
                self.child=None; self.log.close(); self.log=None
                raise
        return 'Orchestrator launched. Check recorded status and logs.'

    def stop(self):
        with self.control_lock:
            self._cleanup_exited()
            if not self.child: return 'No dashboard-owned process is running.'
            p=self.child
            try:
                try:
                    p.send_signal(signal.CTRL_BREAK_EVENT if os.name=='nt' else signal.SIGINT)
                    p.wait(timeout=60)
                except (OSError, subprocess.TimeoutExpired):
                    if not close_process_job(p):
                        if os.name=='nt':
                            subprocess.run(['taskkill','/PID',str(p.pid),'/T','/F'],capture_output=True,timeout=30)
                        else:
                            try: os.killpg(p.pid,signal.SIGKILL)
                            except ProcessLookupError: pass
                    p.wait(timeout=30)
            finally:
                if p.poll() is not None: self._cleanup_exited()
        return 'Dashboard-owned orchestrator stopped.'

    def action(self, action, queue_id=None):
        if action in ('start','stop') and hasattr(self,'master_control'): return self.master_control(action)
        if action=='start': return self.start()
        if action=='stop':
            if not self.allow_control: raise ValueError('Process controls disabled')
            return self.stop()
        if action not in ('approve','reject','duplicate_review','quality_review'): raise ValueError('Unknown action')
        clip=self.get_clip(queue_id)
        with ApplicationLock(self.pub.get('worker_lock','database/publishing_worker.lock')):
            if action=='quality_review':
                if not self.allow_control: raise ValueError('Controls disabled')
                from pipeline.backlog_quality import revalidate
                revalidate(self.config,clip,human=True)
                changed=self.queue.approve_clip(queue_id)
            elif action=='approve':
                from pipeline.intelligent_editing import eligible
                cfg=dict(self.config,editing_v12=dict(self.config.get('editing_v12',{}),pause_uploads=False))
                if not eligible(cfg,clip):
                    from pipeline.backlog_quality import revalidate
                    revalidate(self.config,clip,human=False)
                changed=self.queue.approve_clip(queue_id)
            elif action=='reject': changed=self.queue.reject_clip(queue_id)
            else: changed=self.index.review(queue_id)
        return ('Clip approved for eligible publishing.' if action in ('approve','quality_review') else 'Action recorded.') if changed else 'No change; current state does not allow this action.'

    def page(self):
        s=self.snapshot(); e=lambda x:html.escape('—' if x is None else str(x),quote=True)
        def form(action,label,queue_id=None):
            hidden='' if queue_id is None else f'<input type="hidden" name="id" value="{int(queue_id)}">'
            return f'<form method="post" action="/action"><input type="hidden" name="token" value="{e(self.token)}"><input type="hidden" name="action" value="{action}">{hidden}<button>{e(label)}</button></form>'
        def counts(name,values):
            return '<section><h2>'+e(name)+'</h2><div class="counts">'+''.join(f'<div><strong>{e(v)}</strong><small>{e(k.replace("_"," "))}</small></div>' for k,v in values.items())+'</div></section>'
        jobs=''.join('<tr>'+''.join(f'<td>{e(j[k])}</td>' for k in ('id','title','status','attempts','detector','metadata_verified'))+'</tr>' for j in s['jobs'])
        clips=[]
        for c in s['clips']:
            qid=c['id']; dup=c['duplicate']; matches=dup.get('matches',[]) if dup else []
            match_label='Not indexed' if not dup else ('; '.join(f"#{m['queue_id']} ({', '.join(f'{k} {v:.2f}' for k,v in m['scores'].items())})" for m in matches) or 'No match')
            if dup and dup['reviewed']: match_label+=' · reviewed'
            buttons=''
            quality_label=''
            if self.config.get('editing_v12',{}).get('enabled') is True:
                from pipeline.intelligent_editing import evidence_path
                try:
                    evidence=json.loads(evidence_path(self.get_clip(qid)['video_path']).read_text(encoding='utf-8'))
                    quality_label='Quality passed' if evidence.get('passed') else '; '.join(evidence['decision']['review_reasons'])
                    quality_label+=' · '+str(evidence.get('actual_layout',''))
                    clip=self.get_clip(qid)
                    if c['status']=='pending_review':
                        if not clip.get('source_url') and evidence.get('local_human_review') is not True:
                            quality_label+=' · preview and explicit local approval required'
                            buttons+=form('quality_review','Accept local clip after preview',qid)
                        elif not evidence.get('passed'):
                            buttons+=form('quality_review','Accept after preview',qid)
                except (OSError,ValueError,KeyError,TypeError):
                    quality_label='Legacy/no editing evidence — regenerate'
                    clip=self.get_clip(qid)
                    if not clip.get('source_url') and c['status']=='pending_review':
                        from pipeline.publishing_authorization import PublishingAuthorization
                        try: authorized=PublishingAuthorization(self.config).verify(clip)[0]
                        except (OSError,ValueError,RuntimeError,sqlite3.Error): authorized=False
                        if authorized:
                            quality_label='Authorized local clip — preview and explicitly approve after quality checks'
                            buttons+=form('quality_review','Accept local clip after preview',qid)
            if c['status']=='pending_review': buttons+=form('approve','Approve',qid)
            if c['status'] in ('pending_review','approved'): buttons+=form('reject','Reject',qid)
            if matches and not dup['reviewed']: buttons+=form('duplicate_review','Acknowledge match',qid)
            clips.append(f'<tr data-clip-row="{qid}"><td>{qid}</td><td>{e(c["title"])}<small>{e(c["category"])} · {e(c["duration"])}s</small></td><td>{e(c["status"])}</td><td>{e(match_label)}<small>{e(quality_label)}</small></td><td><a href="/preview?id={qid}">Preview MP4</a></td><td>{buttons}</td></tr>')
        metrics=''.join('<tr>'+''.join(f'<td>{e(r[k])}</td>' for k in ('queue_id','title','views','likes','comments','observed_at'))+'</tr>' for r in s['analytics'])
        controls=(form('start','Start configured orchestrator')+form('stop','Stop dashboard-owned process')) if self.allow_control else '<small>Process controls disabled; use --allow-control to enable.</small>'
        switches=' · '.join(f'{e(k.replace("_"," "))}: {"ON" if v else "OFF"}' for k,v in s['switches'].items())
        services=', '.join(f'{k}: {v}' for k,v in s['services'].items())
        return '''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ClipForge AI — Local dashboard</title><style>
:root{color-scheme:dark}*{box-sizing:border-box}body{font:15px system-ui,sans-serif;background:#0a101c;color:#e7edf8;margin:0;padding:24px;max-width:1500px;margin-inline:auto}header{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}h1{margin:0;font-size:27px;letter-spacing:-.5px}h2{font-size:17px;color:#c4d5f5}small{color:#9fb0cc;display:block;font-size:12px;margin-top:5px}section{background:#121b2b;border:1px solid #24324b;border-radius:12px;padding:18px;margin:16px 0;overflow:auto}.counts{display:flex;flex-wrap:wrap;gap:10px}.counts div{background:#1c2940;border-radius:8px;padding:12px;min-width:105px}.counts strong{font-size:21px;color:#95d9d2}table{width:100%;border-collapse:collapse;min-width:670px}th,td{text-align:left;vertical-align:top;padding:11px;border-bottom:1px solid #2b3850}th{color:#93abc9;font-size:12px;text-transform:uppercase}a{color:#8dc8f8}form{display:inline-block;margin:2px}button,.refresh{border:1px solid #4e6a9a;border-radius:6px;background:#233a60;color:white;padding:8px 12px;cursor:pointer;text-decoration:none;display:inline-block}.note{color:#d9c39a}p{line-height:1.5}</style></head><body>'''+f'<header><div><h1>ClipForge AI</h1><small>Local dashboard · channel {e(s["channel"])}</small></div><div><a class="refresh" href="/automation-setup">Channel &amp; automation setup</a> <a class="refresh" href="/automation-setup#storage">Storage &amp; scheduling</a> <a class="refresh" href="/studio">Custom Clipping Studio</a> <a class="refresh" href="/">Refresh</a></div></header><section><h2>Automation controls</h2><p>Automatic clips: minimum {max(30,int(self.config.get("automation_policy",{}).get("min_duration",30)))} seconds of source content.</p><p>{e(switches)}</p><p>Recorded orchestrator status: <b>{e(s["recorded_orchestrator_state"])}</b> · {e(s["recorded_at"])}<small>This is a persisted snapshot, not a live process check. Dashboard-owned process running: {e(s["dashboard_owned_process_running"])}.</small></p><p>{e(services)} · Free disk: {e(s["disk_free_gb"])} GB</p>{controls}<p class="note">{e(self.message)}</p><small>Approving or acknowledging a duplicate does not bypass source authorization, channel identity, private upload or retry safeguards.</small></section>'+counts('Source registry',s['source_counts'])+counts('Processing queue',s['processing_counts'])+counts('Publishing queue',s['publishing_counts'])+f'<section><h2>Processing jobs (up to 100)</h2><table><thead><tr><th>ID</th><th>Title</th><th>Status</th><th>Attempts</th><th>Detector</th><th>Verified</th></tr></thead><tbody>{jobs}</tbody></table></section><section><h2 id="clip-review">Clip review (latest 100)</h2><p role="status" class="note">{e(self.message)}</p><table><thead><tr><th>ID</th><th>Title</th><th>Status</th><th>Duplicate evidence</th><th>Preview</th><th>Actions</th></tr></thead><tbody>{"".join(clips)}</tbody></table></section><section><h2>Performance snapshots</h2><small>Raw YouTube Data API counters, observed at the displayed time. Snapshots expire after 29 days. Private video metrics may be zero or unavailable.</small><table><thead><tr><th>ID</th><th>Title</th><th>Views</th><th>Likes</th><th>Comments</th><th>Observed UTC</th></tr></thead><tbody>{metrics}</tbody></table></section><small>Local-only development alpha · No remote access supported</small></body></html>'


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,format,*args):
            # No URL, token, or request-body logging.
            pass
        def allowed_host(self):
            return self.headers.get_all('Host')==[f'127.0.0.1:{self.server.server_port}']
        def security_headers(self):
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('X-Frame-Options','DENY')
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; media-src 'self' blob:; img-src 'self' blob:; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        def reply(self,status,body,kind='text/plain; charset=utf-8'):
            if kind.startswith('text/html') and '<body>' in body:
                from pipeline.dashboard_ux import decorate
                body=decorate(body,app,urlsplit(self.path).path)
            data=body.encode('utf-8'); self.send_response(status); self.security_headers(); self.send_header('Content-Type',kind); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
        def workspace_allowed(self):
            auth=getattr(app,'workspace_auth',None)
            return auth is None or auth.authenticated(self.headers)
        def do_GET(self):
            if not self.allowed_host(): return self.reply(403,'Invalid host')
            if not self.workspace_allowed(): return self.reply(401,'Sign in through this workspace’s Master Control first')
            url=urlsplit(self.path)
            try:
                if url.path=='/dashboard-actions.js':
                    from pipeline.dashboard_ux import ACTION_JS
                    return self.reply(200,ACTION_JS,'application/javascript; charset=utf-8')
                if url.path=='/': return self.reply(200,app.page(),'text/html; charset=utf-8')
                if url.path=='/automation-setup':
                    from pipeline.automation_ui import page
                    return self.reply(200,page(app,parse_qs(url.query)),'text/html; charset=utf-8')
                if url.path=='/studio': return self.reply(200,app.studio().page(),'text/html; charset=utf-8')
                if url.path=='/studio-jobs': return self.reply(200,app.studio().job_rows(),'text/html; charset=utf-8')
                if url.path=='/studio-tools.js':
                    from pipeline.creator_progress import SCRIPT
                    return self.reply(200,SCRIPT,'application/javascript; charset=utf-8')
                if url.path in ('/studio-editor','/studio-editor-words','/studio-editor.js','/studio-job-tools.js','/studio-job-source','/studio-editor-music','/studio-download','/studio-download-all'):
                    from pipeline import creator_pro_ui as pro
                    from pipeline.creator_edit import source,transcript,bounds,words_in
                    from pipeline.creator_jobs import scoped,AUDIO,read_json
                    q=parse_qs(url.query); jobs=app.studio().jobs
                    if url.path=='/studio-editor.js': return self.reply(200,pro.SCRIPT,'application/javascript; charset=utf-8')
                    if url.path=='/studio-job-tools.js': return self.reply(200,pro.JOB_SCRIPT,'application/javascript; charset=utf-8')
                    if url.path=='/studio-editor-music':
                        path=scoped(jobs.assets/'music',q['name'][0],AUDIO)
                        return self.stream_preview(path,mimetypes.guess_type(path.name)[0] or 'application/octet-stream')
                    jid=q['job'][0]
                    if url.path=='/studio-editor': return self.reply(200,pro.page(app,jid,int(q.get('clip',['0'])[0])),'text/html; charset=utf-8')
                    if url.path=='/studio-editor-words':
                        data=transcript(jobs,jid); a,b=bounds(q['start'][0],q['end'][0],data['duration'])
                        return self.reply(200,json.dumps(words_in(data,a,b),ensure_ascii=False),'application/json; charset=utf-8')
                    if url.path=='/studio-job-source':
                        from pipeline.preview_media import proxy
                        path=proxy(jobs,source(jobs,jid),force=q.get('compat',['0'])[0]=='1')
                        return self.stream_preview(path,mimetypes.guess_type(path.name)[0] or 'application/octet-stream')
                    if url.path=='/studio-download':
                        i=int(q['clip'][0]); return self.stream_preview(jobs.preview(jid,i),download=f'clip_{i+1:02d}.mp4')
                    if url.path=='/studio-download-all':
                        state=read_json(jobs.job(jid)/'state.json'); paths=[jobs.preview(jid,i) for i in range(len(state['clips']))]
                        if not paths or len(paths)>10 or sum(p.stat().st_size for p in paths)>2*1024**3: raise ValueError('Bulk archive exceeds limits')
                        release=getattr(self,'_release_gate',None)
                        if release is not None: release()
                        with tempfile.TemporaryDirectory() as d:
                            archive=Path(d)/'clips.zip'
                            with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_STORED,allowZip64=True) as z:
                                for i,p in enumerate(paths): z.write(p,f'clip_{i+1:02d}.mp4')
                            return self.stream_preview(archive,'application/zip',download='clipforge_'+jid[:8]+'.zip')
                if url.path=='/studio-input-preview':
                    from pipeline.creator_jobs import scoped,MEDIA
                    from pipeline.preview_media import proxy
                    jobs=app.studio().jobs; q=parse_qs(url.query)
                    return self.stream_preview(proxy(jobs,scoped(jobs.raw,q['name'][0],MEDIA),force=q.get('compat',['0'])[0]=='1'))
                if url.path=='/studio-upload-preview-file':
                    from pipeline.preview_media import cache_dir
                    from pipeline.creator_jobs import scoped
                    name=parse_qs(url.query)['name'][0]
                    if not re.fullmatch(r'[a-f0-9]{64}\.mp4',name): raise ValueError('Invalid preview ID')
                    return self.stream_preview(scoped(cache_dir(app.studio().jobs),name,{'.mp4'}))
                if url.path=='/studio-preview':
                    q=parse_qs(url.query); return self.stream_preview(app.studio().jobs.preview(q['job'][0],int(q['clip'][0])))
                if url.path=='/api/status': return self.reply(200,json.dumps(app.snapshot(),ensure_ascii=False),'application/json; charset=utf-8')
                if url.path=='/preview': return self.stream_preview(app.preview(int(parse_qs(url.query)['id'][0])))
                return self.reply(404,'Not found')
            except (KeyError,ValueError,FileNotFoundError): return self.reply(404,'Unavailable')
            except (BrokenPipeError,ConnectionResetError): return
            except Exception: return self.reply(500,'Dashboard request failed; check local configuration.')
        def stream_preview(self,path,content_type="video/mp4",download=None):
            size=path.stat().st_size; start,end=0,size-1; status=200
            if size<1: return self.reply(404,'Empty video')
            request_range=self.headers.get('Range')
            if request_range:
                match=re.fullmatch(r'bytes=(\d*)-(\d*)',request_range)
                if not match or not any(match.groups()): return self.reply(416,'Invalid byte range')
                a,b=match.groups()
                if not a: start=max(0,size-int(b))
                else: start=int(a); end=min(size-1,int(b)) if b else size-1
                if start>=size or start>end: return self.reply(416,'Invalid byte range')
                status=206
            with path.open('rb') as f:
                release=getattr(self,'_release_gate',None)
                if release is not None: release()
                self.send_response(status); self.security_headers(); self.send_header('Content-Type',content_type); self.send_header('Accept-Ranges','bytes'); self.send_header('Content-Length',str(end-start+1))
                if download: self.send_header('Content-Disposition',f'attachment; filename="{download}"')
                if status==206: self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
                self.end_headers(); f.seek(start); remaining=end-start+1
                while remaining:
                    data=f.read(min(256*1024,remaining))
                    if not data: break
                    self.wfile.write(data); remaining-=len(data)
        def do_POST(self):
            if not self.workspace_allowed(): return self.reply(401,'Sign in through this workspace’s Master Control first')
            if not self.allowed_host() or self.path not in ('/action','/studio-submit','/studio-asset','/studio-brand','/studio-edit-submit','/studio-job-cancel','/studio-job-retry','/studio-job-delete','/automation-setup','/studio-upload-preview'): return self.reply(403,'Forbidden')
            origin=self.headers.get('Origin')
            if origin is not None and origin!=f'http://127.0.0.1:{self.server.server_port}': return self.reply(403,'Origin rejected')
            if self.path=='/automation-setup':
                from pipeline.automation_ui import handle
                try: app.setup_message=handle(app,self)
                except (ValueError,RuntimeError,OSError) as exc: app.setup_message='Request refused: '+str(exc)[:300]
                except Exception: app.setup_message='Setup failed; check local configuration.'
                self.send_response(303); self.security_headers(); self.send_header('Location',getattr(self,'setup_redirect','/automation-setup')); self.end_headers(); return
            if self.path=='/studio-upload-preview':
                from pipeline.preview_media import uploaded_proxy
                try:
                    self.app_token=app.token
                    if not app.allow_control: raise ValueError('Dashboard controls disabled')
                    name=uploaded_proxy(app.studio().jobs,self)
                    return self.reply(200,json.dumps({'name':name}),'application/json; charset=utf-8')
                except (ValueError,RuntimeError,OSError) as exc: return self.reply(400,json.dumps({'message':str(exc)[:300]}),'application/json; charset=utf-8')
                except Exception: return self.reply(500,json.dumps({'message':'Preview conversion failed'}),'application/json; charset=utf-8')
            if self.path in ('/studio-edit-submit','/studio-job-cancel','/studio-job-retry','/studio-job-delete'):
                from pipeline.creator_pro_ui import handle_post
                try:
                    result=handle_post(app,self); app.studio().message=result['message']+((': '+result['job']) if result.get('job') else '')
                    return self.reply(200,json.dumps(result),'application/json; charset=utf-8')
                except (ValueError,RuntimeError,OSError,KeyError,TypeError) as exc:
                    return self.reply(400,json.dumps({'message':str(exc)[:400]}),'application/json; charset=utf-8')
                except Exception:
                    return self.reply(500,json.dumps({'message':'Request failed; inspect local logs'}),'application/json; charset=utf-8')
            if self.path.startswith('/studio-'):
                studio=app.studio()
                try: studio.post(self)
                except (ValueError,RuntimeError,OSError) as exc: studio.message='Request refused: '+str(exc)[:400]
                except Exception: studio.message='Request failed; inspect local worker logs.'
                self.send_response(303); self.security_headers(); self.send_header('Location','/studio#assets' if self.path=='/studio-asset' else '/studio'); self.end_headers(); return
            if self.headers.get('Content-Type','').split(';')[0]!='application/x-www-form-urlencoded': return self.reply(415,'Unsupported form')
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=8192: return self.reply(400,'Invalid body')
                form=parse_qs(self.rfile.read(length).decode('utf-8'),max_num_fields=8)
                if not hmac.compare_digest(form.get('token',[''])[0],app.token): return self.reply(403,'Invalid confirmation token')
                action=form.get('action',[''])[0]; qid=int(form['id'][0]) if 'id' in form else None
                app.message=app.action(action,qid)
            except (ValueError,RuntimeError) as exc: app.message='Action refused: '+str(exc)[:300]
            except Exception: app.message='Action failed; consult local logs.'
            self.send_response(303); self.security_headers(); self.send_header('Location','/#clip-review' if locals().get('qid') is not None else '/'); self.end_headers()
    return Handler


def serve(root,config_path,port=8765,allow_control=False):
    from pipeline.workspace_auth import account_record
    if account_record(root) is not None:
        raise ValueError('Managed workspaces must use authenticated Master Control, not the standalone dashboard')
    app=Dashboard(root,config_path,allow_control)
    server=ThreadingHTTPServer(('127.0.0.1',port),make_handler(app))
    from pipeline.channel_connection import start_verification
    from pipeline.process_containment import install_shutdown_handlers
    start_verification(app,interactive=False)
    install_shutdown_handlers(raise_keyboard_interrupt=True)
    print(f'ClipForge dashboard: http://127.0.0.1:{server.server_port}/',flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        server.server_close()
        app.stop()
