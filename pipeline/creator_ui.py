"""Creator Studio pages for the existing loopback-only dashboard."""
from types import SimpleNamespace
import html
import hmac
import re
import shutil
import uuid
from pathlib import Path
from urllib.parse import parse_qs
from pipeline.creator_jobs import CreatorJobs,MEDIA,AUDIO,IMAGES,write_json,read_json

MAX_UPLOAD=512*1024*1024

def e(x): return html.escape(str(x),quote=True)

def options(values,first=None):
    return (f'<option value="">{e(first)}</option>' if first else '')+''.join(f'<option value="{e(v)}">{e(v.replace("_"," "))}</option>' for v in values)

class CreatorUI:
    def __init__(self,app):
        self.app=app; self.jobs=CreatorJobs(app.root,app.config_path); self.message=''
    def job_rows(self):
        j=self.jobs
        rows=[]
        for job in j.list():
            from pipeline.creator_progress import progress
            stage, detail = progress(j.job(job['id']), job['status'])
            steps={'Audio extraction':1,'Transcription':2,'Highlight detection':3,'Rendering':4,'Metadata':5,'Publishing queue':6,'Finalizing':7,'Completed':7}
            step=steps.get(stage,0)
            bar=f'<progress max="7" value="{step}" aria-label="Stage index, not elapsed percentage"></progress> <small>Stage {step} of 7 (not time percentage)</small>' if job['status'] in ('pending','running') else ''
            jid=job['id']; clips=''.join(f'<div><video controls preload="none" src="/studio-preview?job={jid}&amp;clip={i}"></video><p>{e(c.get("layout",""))} · {float(c.get("duration",0)):.1f}s content · score {float(c.get("score",0)):.3f}</p><p><a href="/studio-editor?job={jid}&amp;clip={i}">Edit this clip</a> · <a href="/studio-download?job={jid}&amp;clip={i}">Download MP4</a></p></div>' for i,c in enumerate(job.get('clips',[])))
            spec=read_json(j.job(jid)/'job.json')
            controls=[]
            if job['status'] in ('completed','no_clips_generated'):
                controls.append(f'<a href="/studio-editor?job={jid}&amp;clip=-1">New manual clip</a>')
                if job.get('clips'): controls.append(f'<a href="/studio-download-all?job={jid}">Download all clips ZIP</a>')
            if self.app.allow_control:
                def button(action,label): return f'<button type="button" data-job-action="{action}" data-job="{jid}" data-token="{e(self.app.token)}">{label}</button>'
                if job['status'] in ('running','pending') and not spec.get('queue'):
                    controls.append(button('cancel','Request cancel') if not (j.job(jid)/'cancel.requested').exists() else 'Cancellation requested')
                if job['status'] in ('failed','cancelled'): controls.append(button('retry','Retry'))
                if job['status'] not in ('running','pending') and not spec.get('queue'): controls.append(button('delete','Delete job'))
            actions=' · '.join(controls)
            rows.append(f'<section><h3>{e(job["name"])} <span>{e(job["status"])}</span></h3><small>{e(jid)} · {e(job["settings"]["layout"])} · {e(job.get("error",""))}</small><p class="progress">{e(stage)} · {e(detail)}</p>{bar}<p>{actions}</p><div class="videos">{clips}</div></section>')
        return ''.join(rows) or '<section>No creative jobs yet.</section>'
    def page(self):
        j=self.jobs; token=f'<input type="hidden" name="token" value="{e(self.app.token)}">'
        from pipeline.local_source_policy import local_only, MESSAGE
        restricted=local_only(j.config)
        remote_field='' if restricted else '<label>YouTube URL<input name="url" placeholder="https://www.youtube.com/watch?v=..."></label>'
        local_confirmation='<label><input type="checkbox" name="local_origin" value="yes"> This is my original or lawfully supplied local file, not an unauthorized platform download (select for local input).</label>'
        parents=[x['id'] for x in j.list() if x['status'] in ('completed','no_clips_generated')]
        disabled='' if self.app.allow_control else ' disabled'
        return '''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ClipForge Creator Studio</title><style>
:root{color-scheme:dark}*{box-sizing:border-box}body{background:#0a101c;color:#e7edf8;font:15px system-ui;margin:0 auto;max-width:1250px;padding:24px}a{color:#91caff}header{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:14px}section{background:#121b2b;border:1px solid #293953;border-radius:12px;padding:20px;margin:18px 0}h1{margin:0}h2{margin-top:0;color:#b6d2f5}label{display:block;color:#becce4;margin:10px 0}input,select,textarea{display:block;width:100%;background:#0a101c;color:#f0f5ff;border:1px solid #40516c;border-radius:6px;padding:9px;margin-top:5px}input[type=checkbox]{display:inline;width:auto}button{background:#266c76;color:white;border:0;border-radius:7px;padding:12px 20px;font-weight:700;cursor:pointer}button:disabled{opacity:.45}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}.videos{display:flex;flex-wrap:wrap;gap:14px}.videos video{width:220px;max-width:100%;background:black}small,p{line-height:1.5;color:#b0bfd8}span{font-size:13px;color:#8be1c8}.note{color:#f1ce9a}textarea{min-height:90px}</style></head><body>'''+f'''<header><div><h1>Creator Studio Pro</h1><p>Custom clipping · {e(self.app.channel)}</p></div><nav><a href="/">Automation dashboard</a> · <a href="/studio">Refresh jobs</a></nav></header>
<p class="note">{e(self.message)}</p><p>{e(MESSAGE) if restricted else "Legacy development source mode; not approved for public distribution."}</p><section><h2>Create clips</h2><p>Choose an input and a layout. The job runs separately from the existing automation. Stop the orchestrator before rendering; settings are isolated and automatic uploads are never enabled here. Natural language supports known keywords, clip count and duration—not arbitrary editing commands.</p>
<form action="/studio-submit" method="post" enctype="multipart/form-data">{token}<div class="grid">
<label>Input type<select name="source_type">{options(['local','upload','regenerate'] if restricted else ['local','youtube','upload','regenerate'])}</select></label>
<label>Local video<select name="local">{options(j.choices(j.raw,MEDIA),'Select local video')}</select></label>
{remote_field}
{local_confirmation}
<label>Upload video (up to 512 MB)<input type="file" name="video" accept="video/*"></label>
<label>Regenerate from completed job<select name="parent">{options(parents,'Select job')}</select></label>
<label>Content type<select name="category">{options(['auto','gaming','podcast','irl','vlog','interview','educational','motivation','comedy','general'])}</select></label>
<label>Editing layout<select name="layout">{options(['auto','gaming_split','blurred_background','center_crop','smart_crop','original'])}</select></label>
<label>Highlight objective<select name="objective">{options(['auto','balanced','funny','motivational','emotional','informative','exciting'])}</select></label>
<label>Maximum clips (blank = instructions/default)<input type="number" name="max_clips" min="1" max="10" placeholder="3"></label>
<label>Minimum seconds<input type="number" name="min_duration" min="5" max="120" value="20"></label>
<label>Maximum seconds (blank = instructions/default)<input type="number" name="max_duration" min="5" max="120" placeholder="45"></label>
<label>Gaming facecam x,y,w,h (fractions 0–1)<input name="facecam" value="0.02,0.02,0.28,0.28"></label>
<label><input type="checkbox" name="auto_facecam" value="yes"> Estimate stable corner facecam (YuNet; manual fallback)</label>
<label>Facecam height fraction<input name="split" type="number" min="0.2" max="0.5" step="0.05" value="0.35"></label>
<label>Captions<select name="captions"><option value="on">On</option><option value="off">Off</option></select></label>
<label>Caption highlight color<select name="caption_color">{options(['yellow','white','cyan','green'],'Configured default')}</select></label>
<label>Caption font<select name="font">{options(['Arial','Verdana','Tahoma','Calibri'],'Configured default')}</select></label>
<label>Caption size<input type="number" name="font_size" min="30" max="120" placeholder="Configured default"></label>
<label>Background music<select name="music">{options(['auto']+j.choices(j.assets/'music',AUDIO),'No music')}</select></label>
<label>Music volume (0–0.30)<input name="music_volume" type="number" min="0" max="0.3" step="0.01" value="0.10"></label>
<label>Brand kit<select name="brand">{options(j.choices(j.assets/'brands',{'.json'}),'No brand')}</select></label>
<label>Custom outro (overrides brand)<select name="outro">{options(j.choices(j.assets/'outros',MEDIA),'No custom outro')}</select></label></div>
<div id="layout-preview" style="display:flex;gap:20px;align-items:center;flex-wrap:wrap"><div id="layout-diagram" style="width:90px;height:160px;background:#283c54;border:2px solid #6784a0;display:grid;place-items:center;text-align:center;white-space:pre-line"></div><div><strong>Layout preview (schematic)</strong><p id="layout-note"></p><button type="button" id="crop-open">Select facecam visually</button></div></div>
<div id="crop-panel" hidden><p>Pause a local, uploaded, or completed-job video, then drag a rectangle on the frame. Incompatible sources are converted to a temporary H.264 preview. Coordinates are normalized automatically.</p><div style="position:relative;display:inline-block;max-width:100%"><video id="crop-video" playsinline controls style="display:block;width:640px;max-width:100%"></video><canvas id="crop-canvas" style="position:absolute;inset:0;width:100%;height:100%;pointer-events:none;touch-action:none"></canvas></div><p><button type="button" id="crop-draw">Draw rectangle</button> <button type="button" id="crop-play">Return to playback</button></p><p id="crop-msg"></p></div>
<label>Custom instructions<textarea name="instructions" maxlength="2000" placeholder="Find 3 funny clips under 40 seconds, facecam above gameplay, yellow captions."></textarea></label>
<p>Gaming uses the manually specified facecam rectangle and preserves full gameplay below. Smart crop tries an existing YuNet ONNX model, then available Haar face detection, and falls back to blurred framing when no reliable face is found. Auto category is keyword-based.</p>
<label><input type="checkbox" name="queue" value="yes"> Register in publishing queue for review (existing authorization gate still applies)</label>
<label><input type="checkbox" name="authorized" value="yes" required> I have content rights and applicable platform permission to acquire and reuse this video and rights to any selected music and branding.</label>
<button{disabled}>Generate clips</button></form></section>
<section id="assets"><h2>Music library &amp; custom outros</h2><form action="/studio-asset" method="post" enctype="multipart/form-data">{token}<div class="grid"><label>Asset type<select name="kind"><option value="music">Licensed music</option><option value="outros">Outro video (max 10s)</option></select></label><label>File<input type="file" name="asset" required></label></div><label><input type="checkbox" name="authorized" value="yes" required> I have rights to use this asset.</label><button{disabled}>Add asset</button></form></section>
<section><h2>Brand kits</h2><form id="brand-form" action="/studio-brand" method="post" enctype="multipart/form-data">{token}<div class="grid"><label>Channel display name<input name="name" maxlength="60" required></label><label>Call to action<input name="cta" maxlength="80" value="Subscribe for more"></label><label>Profile picture (optional)<input type="file" name="photo" accept="image/png,image/jpeg"></label><label>Outro duration (1–5s)<input name="duration" type="number" min="1" max="5" step="0.5" value="2.5"></label><label>Theme<select name="theme"><option>midnight</option><option>plum</option><option>ocean</option><option>paper</option></select></label><label>Animation<select name="animation"><option>fade</option><option>zoom</option><option>static</option></select></label></div><div id="brand-draft" style="width:144px;height:256px;background:#101827;color:white;display:flex;flex-direction:column;justify-content:center;align-items:center;text-align:center;border-radius:8px;gap:12px;padding:10px;margin:12px 0"><div id="brand-avatar" style="width:50px;height:50px;border-radius:50%;background:#293c59;display:grid;place-items:center;overflow:hidden">C</div><strong id="brand-name">Channel name</strong><small id="brand-cta" style="color:#82d9cf">Subscribe for more</small></div><p>Draft brand card. Export uses the selected animation.</p><label><input type="checkbox" name="authorized" value="yes" required> I have rights to these brand assets.</label><button{disabled}>Save brand kit</button></form></section><h2>Recent creative jobs</h2>'''+'<div id="creative-jobs">'+self.job_rows()+'</div><script src="/studio-tools.js" defer></script><script src="/studio-job-tools.js" defer></script></body></html>'
    def post(self,handler):
        if not self.app.allow_control: raise ValueError('Launch dashboard with --allow-control')
        length=int(handler.headers.get('Content-Length','0'))
        if not 0<length<=MAX_UPLOAD: raise ValueError('Request exceeds 512 MB limit')
        if handler.headers.get('Content-Type','').split(';')[0]!='multipart/form-data': raise ValueError('Unsupported form')
        # Streaming multipart parser spools large file parts to temporary files.
        raw={}; files={}; opened=[]
        def on_field(field):
            key=(field.field_name or b'').decode('utf-8'); value=field.value or b''
            if len(raw)+len(files)>=40 or len(value)>8192 or key in raw or key in files: raise ValueError('Invalid form field')
            raw[key]=value.decode('utf-8')
        def on_file(field):
            opened.append(field)
            key=(field.field_name or b'').decode('utf-8'); name=(field.file_name or b'').decode('utf-8')
            if len(raw)+len(files)>=40 or key in raw or key in files: raise ValueError('Invalid file field')
            field.file_object.seek(0); files[key]=SimpleNamespace(filename=name,file=field.file_object)
        try:
            try:
                from python_multipart import parse_form
            except ImportError as exc:
                raise RuntimeError('Creator Studio form uploads require python-multipart (`pip install -r requirements-creator.txt`).') from exc
            parse_form({'Content-Type':handler.headers['Content-Type'].encode('utf-8'),'Content-Length':str(length).encode('ascii')},handler.rfile,on_field,on_file)
            if not hmac.compare_digest(raw.get('token',''),self.app.token): raise ValueError('Invalid confirmation token')
            if raw.get('authorized')!='yes': raise ValueError('Rights confirmation required')
            def part(key):
                field=files.get(key)
                return field if field is not None and field.filename else None
            def save_asset(field,folder,extensions,limit):
                if field is None: raise ValueError('Choose an asset')
                name=Path(field.filename.replace('\\','/')).name; ext=Path(name).suffix.lower()
                if ext not in extensions: raise ValueError('Unsupported asset extension')
                field.file.seek(0,2); size=field.file.tell(); field.file.seek(0)
                if not 0<size<=limit: raise ValueError('Invalid asset size')
                stem=re.sub(r'[^A-Za-z0-9_-]+','_',Path(name).stem)[:50] or 'asset'; path=folder/(stem+'_'+uuid.uuid4().hex[:8]+ext)
                with path.open('xb') as f: shutil.copyfileobj(field.file,f,1024*1024)
                return path.name
            if handler.path=='/studio-submit': self.message='Job submitted: '+self.jobs.submit(raw,part('video'))
            elif handler.path=='/studio-asset':
                kind=raw.get('kind'); allowed={'music':AUDIO,'outros':MEDIA}
                if kind not in allowed: raise ValueError('Invalid asset type')
                self.message='Asset saved: '+save_asset(part('asset'),self.jobs.assets/kind,allowed[kind],100*1024*1024)
            elif handler.path=='/studio-brand':
                name=raw.get('name','').strip()[:60]; duration=float(raw.get('duration','2.5'))
                if not name or not 1<=duration<=5: raise ValueError('Invalid brand name or duration')
                from pipeline.creator_brand import THEMES,ANIMATIONS
                theme=raw.get('theme','midnight'); animation=raw.get('animation','fade')
                if theme not in THEMES or animation not in ANIMATIONS: raise ValueError('Invalid brand appearance')
                folder=self.jobs.assets/'brands'; photo=save_asset(part('photo'),folder,IMAGES,10*1024*1024) if part('photo') is not None else None
                filename=(re.sub(r'[^A-Za-z0-9_-]+','_',name)[:40] or 'brand')+'_'+uuid.uuid4().hex[:8]+'.json'
                write_json(folder/filename,dict(name=name,cta=raw.get('cta','Subscribe for more')[:80],duration=duration,photo=photo,theme=theme,animation=animation)); self.message='Brand kit saved: '+filename
        finally:
            for field in opened: field.close()
