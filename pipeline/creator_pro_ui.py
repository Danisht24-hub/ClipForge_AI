"""Clip editor routes. All sources and assets are resolved inside the active profile."""
import html
import json
import hmac
import shutil
from pathlib import Path
from urllib.parse import urlencode
from pipeline.creator_jobs import read_json, scoped, AUDIO, MEDIA, write_json
from pipeline.creator_edit import source, transcript, words_in, bounds
from pipeline.application_lock import ApplicationLock
from pipeline.creative_editor import probe_duration, LAYOUTS


def e(x): return html.escape(str(x),quote=True)


def opts(values,selected='',blank=None):
    return (f'<option value="">{e(blank)}</option>' if blank is not None else '')+''.join(f'<option value="{e(v)}"'+(' selected' if str(v)==str(selected) else '')+f'>{e(str(v).replace("_"," "))}</option>' for v in values)


def settings_raw(jobs,s):
    raw={k:v for k,v in s.items() if k in ('category','layout','objective','max_clips','min_duration','max_duration','instructions','split','music_volume','caption_color','font','font_size','caption_position')}
    raw['captions']='on' if s.get('captions',True) else 'off'
    raw['facecam']=','.join(map(str,s.get('facecam',[.02,.02,.28,.28])))
    raw['auto_facecam']='yes' if s.get('auto_facecam') else 'no'
    for key,folder,extensions in [('music','music',AUDIO),('brand','brands',{'.json'}),('outro','outros',MEDIA)]:
        if s.get(key):
            base=(jobs.assets/folder).resolve(); path=Path(s[key]).resolve()
            if path.is_relative_to(base) and path.is_file() and path.suffix.lower() in extensions: raw[key]=path.relative_to(base).as_posix()
    return raw


def page(app,jid,index=0):
    jobs=app.studio().jobs; work=jobs.job(jid); state=read_json(work/'state.json'); spec=read_json(work/'job.json')
    if state['status'] not in ('completed','no_clips_generated'): raise ValueError('Source job not completed')
    original=source(jobs,jid); data=transcript(jobs,jid); duration=min(float(data['duration']),probe_duration(original))
    if duration<1: raise ValueError('Source is too short')
    clips=state.get('clips',[])
    if index==-1: start,end=0,min(duration,30)
    elif 0<=index<len(clips): start,end=float(clips[index]['start']),min(duration,float(clips[index]['end']))
    else: raise ValueError('Invalid clip index')
    start,end=bounds(start,end,duration)
    s=settings_raw(jobs,spec['settings']); cfg=jobs.config.get('subtitles',{})
    q=e(urlencode({'job':jid})); disabled='' if app.allow_control else ' disabled'
    links=' '.join(f'<a class="chip" href="/studio-editor?{q}&amp;clip={i}">Clip {i+1} · {float(c["duration"]):.1f}s</a>' for i,c in enumerate(clips))
    face=s.get('facecam','0.02,0.02,0.28,0.28')
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ClipForge Pro · Edit clip</title><style>{CSS}</style></head><body>
<header><div><div class="eyebrow">CLIPFORGE / CREATOR PRO</div><h1>Edit clip</h1><p>{e(spec['name'])} · {duration:.2f}s source · Non-destructive revision</p></div><nav><a href="/studio">Creator Studio</a> · <a href="/">Automation</a></nav></header>
<div class="chips">{links} <a class="chip" href="/studio-editor?{q}&amp;clip=-1">New manual range</a></div>
<form id="editor" data-job="{e(jid)}" data-duration="{duration:.6f}"><input type="hidden" name="token" value="{e(app.token)}"><div class="workspace"><section><h2>01 · Source &amp; timeline</h2><video id="source" controls playsinline preload="metadata" src="/studio-job-source?{q}"></video><p id="source-status" role="status">Preparing source preview…</p><button type="button" id="compat-preview">Retry compatible preview</button><div class="range"><div id="selected-range"></div></div><div class="grid"><label>In (source seconds)<input name="manual_start" type="number" min="0" max="{duration:.6f}" step="0.001" value="{start:.6f}"></label><label>Out (source seconds)<input name="manual_end" type="number" min="0" max="{duration:.6f}" step="0.001" value="{end:.6f}"></label></div><input aria-label="In point slider" id="in-slider" type="range" min="0" max="{duration:.6f}" step="0.01" value="{start}"><input aria-label="Out point slider" id="out-slider" type="range" min="0" max="{duration:.6f}" step="0.01" value="{end}"><p id="range-info"></p><div class="actions"><button type="button" id="mark-in">Set in at playhead</button><button type="button" id="mark-out">Set out at playhead</button><button type="button" id="play-range">Play selection</button><button type="button" id="pause">Pause</button></div><p>Use source timestamps. The selected range must be 1–120 seconds. Original files remain unchanged.</p></section>
<section class="preview"><h2>02 · Vertical preview</h2><canvas id="preview" width="360" height="640" aria-label="Approximate vertical layout preview"></canvas><p>Browser draft preview. Smart tracking, ASS word animation, audio ducking and outros are rendered by FFmpeg in the export, not by this canvas.</p></section>
<section><h2>03 · Style &amp; sound</h2><label>Layout<select name="layout">{opts(LAYOUTS,s['layout'])}</select></label><label>Facecam x,y,w,h<input name="facecam" value="{e(face)}"></label><label>Facecam height<input name="split" type="number" min=".2" max=".5" step=".05" value="{s.get('split',.35)}"></label><label class="check"><input type="checkbox" name="auto_facecam" value="yes" {'checked' if s.get('auto_facecam')=='yes' else ''}> Estimate facecam</label><input type="hidden" name="category" value="{e(s['category'])}"><label>Captions<select name="captions">{opts(['on','off'],s['captions'])}</select></label><div class="grid"><label>Font<select name="font">{opts(['Arial','Verdana','Tahoma','Calibri'],s.get('font',cfg.get('font','Arial')))}</select></label><label>Font size<input type="number" name="font_size" min="30" max="120" value="{e(s.get('font_size',cfg.get('font_size',76)))}"></label></div><label>Highlight color<select name="caption_color">{opts(['yellow','white','cyan','green'],s.get('caption_color','yellow'))}</select></label><label>Caption vertical position (10–90%)<input type="number" name="caption_position" min="10" max="90" step="1" value="{e(spec['settings'].get('caption_position',round(float(cfg.get('position_y',960))/19.2)))}"></label><label>Music<select name="music">{opts(jobs.choices(jobs.assets/'music',AUDIO),s.get('music',''),'No music')}</select></label><label>Music volume<input name="music_volume" type="number" min="0" max=".3" step=".01" value="{s.get('music_volume',.1)}"></label><button type="button" id="music-preview">Audition music</button><audio id="music" controls preload="none"></audio><label>Brand kit<select name="brand">{opts(jobs.choices(jobs.assets/'brands',{'.json'}),s.get('brand',''),'No brand')}</select></label><label>Custom outro<select name="outro">{opts(jobs.choices(jobs.assets/'outros',MEDIA),s.get('outro',''),'No custom outro')}</select></label><label>Editing instructions (supported commands)<textarea name="instructions" maxlength="2000" placeholder="no captions, no music, yellow captions, center crop"></textarea></label><button type="button" id="interpret">Apply supported commands</button></section></div>
<section><h2>04 · Caption corrections</h2><p>Correct words and their source timestamps. Empty text removes that word from subtitles. Changing the range requires reloading words; edits to the original transcript are never made.</p><button id="load-words" type="button">Load words for selected range</button><p id="caption-status" role="status"></p><div class="word-scroll"><table><thead><tr><th>Text</th><th>Start (s)</th><th>End (s)</th></tr></thead><tbody id="words"></tbody></table></div></section>
<section class="export"><div><h2>05 · Export a revision</h2><p>Creates a new isolated MP4 and metadata. Reuses the saved transcript, skips automatic highlight analysis, and never registers this revision for publishing.</p><label class="check"><input type="checkbox" name="authorized" value="yes" required> I have permission to reuse this source and selected assets.</label><p id="message" role="status"></p></div><button type="submit"{disabled}>Render revision</button></section></form><script src="/studio-editor.js" defer></script></body></html>'''


def handle_post(app,handler):
    if not app.allow_control: raise ValueError('Enable dashboard controls first')
    if handler.headers.get('Content-Type','').split(';')[0]!='application/json': raise ValueError('Expected JSON request')
    length=int(handler.headers.get('Content-Length','0'))
    if not 0<length<=256*1024: raise ValueError('Invalid request size')
    raw=json.loads(handler.rfile.read(length).decode('utf-8'))
    if not isinstance(raw,dict) or not isinstance(raw.get('token'),str) or not hmac.compare_digest(raw['token'],app.token): raise ValueError('Invalid confirmation token')
    if raw.get('authorized')!='yes': raise ValueError('Explicit confirmation required')
    jobs=app.studio().jobs
    if handler.path=='/studio-edit-submit':
        raw.update(source_type='regenerate',queue='no',max_clips='1',min_duration='5',max_duration='120')
        jid=jobs.submit(raw); return {'job':jid,'message':'Revision submitted'}
    jid=raw.get('job',''); work=jobs.job(jid); state=read_json(work/'state.json'); spec=read_json(work/'job.json')
    if handler.path=='/studio-job-cancel':
        if state['status'] not in ('pending','running') or spec.get('queue'): raise ValueError('Only active non-publishing jobs can be cancelled')
        (work/'cancel.requested').touch(); return {'message':'Cancellation requested; worker stops at the next stage boundary'}
    if handler.path=='/studio-job-retry':
        if state['status'] not in ('failed','cancelled'): raise ValueError('Only failed or cancelled jobs can be retried')
        retry=settings_raw(jobs,spec['settings']); retry.update(source_type='regenerate',parent=jid,authorized='yes',queue='no')
        if spec.get('manual'):
            m=spec['manual']; retry.update(parent=spec['parent'],manual_start=m['start'],manual_end=m['end'],caption_edits=m['caption_edits'])
        return {'job':jobs.submit(retry),'message':'Retry submitted without publishing'}
    if handler.path=='/studio-job-delete':
        if raw.get('confirm')!=jid: raise ValueError('Job deletion confirmation mismatch')
        with jobs.submit_lock:
            guard=ApplicationLock(jobs.lock)
            if not guard.acquire(): raise ValueError('Stop active creator work before deletion')
            try:
                state=read_json(work/'state.json')
                if state['status'] in ('pending','running') or spec.get('queue'): raise ValueError('Active or publishing jobs cannot be deleted')
                # Prevent deletion of output referenced in the existing publishing queue.
                output=(jobs.clips/jid).resolve()
                if not output.is_relative_to(jobs.clips.resolve()): raise ValueError('Invalid output directory')
                for item in app.queue.get_clips():
                    if Path(item['video_path']).resolve().is_relative_to(output): raise ValueError('Publishing queue references this output')
                # Child jobs retain their own source snapshots, but manual retry needs its original parent.
                for item in jobs.base.glob('*/job.json'):
                    if item.parent!=work and read_json(item).get('parent')==jid: raise ValueError('Job has dependent revisions; delete those first')
                if output.exists(): shutil.rmtree(output)
                shutil.rmtree(work); jobs.processes.pop(jid,None)
            finally: guard.release()
        return {'message':'Job and its local outputs deleted'}
    raise ValueError('Unknown operation')


CSS='''*{box-sizing:border-box}:root{color-scheme:dark}body{font:15px system-ui;background:#0a101b;color:#e7edf8;max-width:1600px;margin:auto;padding:24px}header,.export{display:flex;align-items:center;justify-content:space-between;gap:24px;flex-wrap:wrap}h1{font-size:36px;margin:6px 0}h2{font-size:18px;color:#a8dce5;margin:0 0 16px}.eyebrow{letter-spacing:.18em;font-size:11px;color:#7fb6c2;font-weight:bold}a{color:#94d9ff}p{color:#a8b9ce;line-height:1.5}section{background:#121b2a;border:1px solid #2a3b51;border-radius:13px;padding:18px;margin:12px 0;min-width:0}.workspace{display:grid;grid-template-columns:minmax(300px,1.4fr) minmax(180px,.8fr) minmax(260px,1fr);gap:14px;align-items:start}video{width:100%;background:black;border-radius:8px}canvas{width:100%;max-width:360px;height:auto;display:block;margin:auto;background:black;border:1px solid #43556b;border-radius:8px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}label{display:block;margin:9px 0;color:#c8d6e6;font-size:13px}input,select,textarea{background:#0a101b;border:1px solid #43536a;color:#e7edf8;border-radius:6px;padding:9px;width:100%;display:block;margin-top:5px}input[type=range]{padding:0;accent-color:#53c7c2}input[type=checkbox]{width:auto;display:inline;margin-right:7px}button,.chip{background:#1c6872;color:#fff;border:1px solid #367b84;border-radius:7px;padding:10px 14px;cursor:pointer;font-weight:650;text-decoration:none;display:inline-block}button:disabled{opacity:.4}button[type=submit]{background:#218f8b;font-size:16px}.chips,.actions{display:flex;gap:7px;flex-wrap:wrap}.range{height:16px;background:#283849;position:relative;border-radius:5px;margin-top:14px;overflow:hidden}#selected-range{position:absolute;background:#53c7c2;height:100%}.word-scroll{max-height:320px;overflow:auto}table{border-collapse:collapse;width:100%}th{position:sticky;top:0;background:#1e3043;text-align:left}td,th{padding:7px;border-bottom:1px solid #304155}td:first-child{width:55%}audio{width:100%;margin-top:10px}#message,#caption-status{color:#f9ce8a}@media(max-width:1000px){.workspace{grid-template-columns:1fr 1fr}.workspace section:last-child{grid-column:1/-1}}@media(max-width:650px){body{padding:12px}.workspace{grid-template-columns:1fr}.workspace section:last-child{grid-column:auto}}'''

SCRIPT=r'''
(()=>{
 const form=document.querySelector('#editor'), v=document.querySelector('#source'), c=document.querySelector('#preview'), ctx=c.getContext('2d'), music=document.querySelector('#music');
 const field=n=>form.elements.namedItem(n), el=id=>document.getElementById(id), duration=Number(form.dataset.duration), jid=form.dataset.job;
 let words=[], loadedRange='', bounded=false, loading=false;
 function range(){return [Number(field('manual_start').value),Number(field('manual_end').value)];}
 function valid(){const [a,b]=range();return Number.isFinite(a)&&Number.isFinite(b)&&a>=0&&b<=duration+.001&&b-a>=1&&b-a<=120;}
 function key(){return range().join(',');}
 function dirty(){return words.some(w=>w.inputs.some((x,i)=>x.value!==w.initial[i]));}
 function updateRange(){const [a,b]=range();el('in-slider').value=a;el('out-slider').value=b;el('selected-range').style.left=(100*a/duration)+'%';el('selected-range').style.width=(100*Math.max(0,b-a)/duration)+'%';el('range-info').textContent=valid()?`${a.toFixed(2)} – ${b.toFixed(2)} s · ${(b-a).toFixed(2)} s selected`:'Choose a valid 1–120 second range';if(loadedRange!==key())el('caption-status').textContent='Range changed. Reload words before editing or exporting.';}
 ['manual_start','manual_end'].forEach(n=>field(n).addEventListener('input',updateRange));
 el('in-slider').oninput=e=>{field('manual_start').value=e.target.value;updateRange();v.currentTime=Number(e.target.value);};el('out-slider').oninput=e=>{field('manual_end').value=e.target.value;updateRange();v.currentTime=Number(e.target.value);};
 el('mark-in').onclick=()=>{field('manual_start').value=v.currentTime.toFixed(3);updateRange();};el('mark-out').onclick=()=>{field('manual_end').value=Math.min(duration,v.currentTime).toFixed(3);updateRange();};
 el('play-range').onclick=()=>{if(!valid())return;bounded=true;v.currentTime=range()[0];v.play().catch(()=>{});};el('pause').onclick=()=>{v.pause();music.pause();};
 let retried=false;const status=el('source-status');const retry=()=>{retried=true;status.textContent='Preparing compatible H.264 preview…';v.src='/studio-job-source?'+new URLSearchParams({job:jid,compat:'1'});v.load();};el('compat-preview').onclick=retry;v.addEventListener('loadeddata',()=>{status.textContent='Source preview ready.';});v.addEventListener('error',()=>{if(!retried)retry();else status.textContent='Source preview unavailable. Check the source file and FFmpeg. Exported clip preview remains available in Creator Studio.';});if(v.error)retry();else if(v.readyState>=2)status.textContent='Source preview ready.';
 v.addEventListener('timeupdate',()=>{if(bounded&&v.currentTime>=range()[1]){v.pause();bounded=false;}});v.addEventListener('loadedmetadata',()=>{v.currentTime=range()[0];});
 async function load(){if(!valid()||loading)return;if(dirty()&&!confirm('Discard the current unsaved caption edits and reload?'))return;loading=true;const selected=key();try{let [a,b]=range();const r=await fetch('/studio-editor-words?'+new URLSearchParams({job:jid,start:a,end:b}));if(!r.ok)throw Error('Could not load caption words');const rows=await r.json();if(key()!==selected)return;words=[];el('words').replaceChildren();for(const w of rows){const row=document.createElement('tr');const inputs=[w.text,w.start,w.end].map((value,i)=>{const td=document.createElement('td'),x=document.createElement('input');x.type=i?'number':'text';if(i){x.step='any';x.min=0;x.max=duration;}else{x.maxLength=100;}x.value=value;x.setAttribute('aria-label',['Caption word','Start seconds','End seconds'][i]);td.append(x);row.append(td);return x;});words.push({...w,inputs,initial:inputs.map(x=>x.value)});el('words').append(row);}loadedRange=selected;el('caption-status').textContent=`${words.length} words loaded. Corrections apply only to this revision.`;}catch(err){el('caption-status').textContent=err.message;}finally{loading=false;}}
 el('load-words').onclick=load;
 function drawFit(sx,sy,sw,sh,x,y,w,h,cover=false){if(sw<=0||sh<=0||w<=0||h<=0)return;const scale=(cover?Math.max:Math.min)(w/sw,h/sh);ctx.save();ctx.beginPath();ctx.rect(x,y,w,h);ctx.clip();ctx.drawImage(v,sx,sy,sw,sh,x+(w-sw*scale)/2,y+(h-sh*scale)/2,sw*scale,sh*scale);ctx.restore();}
 function draw(){const W=c.width,H=c.height,sw=v.videoWidth,sh=v.videoHeight;ctx.fillStyle='#000';ctx.fillRect(0,0,W,H);if(sw&&sh&&v.readyState>=2){const mode=field('layout').value;if(mode==='blurred_background'){ctx.filter='blur(13px) brightness(.75)';drawFit(0,0,sw,sh,0,0,W,H,true);ctx.filter='none';drawFit(0,0,sw,sh,0,0,W,H);}else if(mode==='gaming_split'){let [x,y,w,h]=field('facecam').value.split(',').map(Number),split=Number(field('split').value);if([x,y,w,h,split].every(Number.isFinite)&&x>=0&&y>=0&&w>0&&h>0&&x+w<=1.000001&&y+h<=1.000001&&split>=.2&&split<=.5){drawFit(x*sw,y*sh,w*sw,h*sh,0,0,W,H*split);drawFit(0,0,sw,sh,0,H*split,W,H*(1-split));}}else drawFit(0,0,sw,sh,0,0,W,H,mode==='center_crop'||mode==='smart_crop');
 if(field('captions').value==='on'){const current=words.filter(w=>Number(w.inputs[1].value)<=v.currentTime&&Number(w.inputs[2].value)>v.currentTime).map(w=>w.inputs[0].value).join(' ');if(current){ctx.font=`bold ${Math.max(10,Math.min(40,Number(field('font_size').value)/3))}px ${field('font').value}`;ctx.textAlign='center';ctx.textBaseline='middle';ctx.lineWidth=4;ctx.strokeStyle='#000';ctx.fillStyle=({yellow:'#ffde35',white:'#fff',cyan:'#7ffcff',green:'#5cff75'})[field('caption_color').value]||'#fff';let y=H*Math.max(.1,Math.min(.9,Number(field('caption_position').value)/100));ctx.strokeText(current.toUpperCase(),W/2,y,W*.94);ctx.fillText(current.toUpperCase(),W/2,y,W*.94);}}
 }requestAnimationFrame(draw);}
 el('music-preview').onclick=()=>{const name=field('music').value;if(!name){music.pause();return;}music.src='/studio-editor-music?'+new URLSearchParams({name});music.volume=Math.max(0,Math.min(.3,Number(field('music_volume').value)));music.play().catch(()=>{});};field('music_volume').oninput=()=>{music.volume=Math.max(0,Math.min(.3,Number(field('music_volume').value)));};
 el('interpret').onclick=()=>{let t=field('instructions').value.toLowerCase();let changed=[];const set=(n,x)=>{field(n).value=x;changed.push(n+': '+x);};if(/no (captions|subtitles)|without (captions|subtitles)/.test(t))set('captions','off');else if(/enable (captions|subtitles)|with (captions|subtitles)/.test(t))set('captions','on');if(/no (background )?music|without music/.test(t))set('music','');for(let color of ['yellow','white','cyan','green'])if(t.includes(color+' captions')||t.includes(color+' subtitles'))set('caption_color',color);if(t.includes('center crop')||t.includes('centre crop'))set('layout','center_crop');else if(t.includes('blurred'))set('layout','blurred_background');else if(t.includes('facecam')||t.includes('gameplay below'))set('layout','gaming_split');else if(t.includes('full-screen')||t.includes('smart crop'))set('layout','smart_crop');else if(t.includes('original framing'))set('layout','original');const sz=t.match(/(?:caption|font) size\s*(\d+)/);if(sz&&+sz[1]>=30&&+sz[1]<=120)set('font_size',sz[1]);const vol=t.match(/music volume\s*(\d+)\s*%/);if(vol&&+vol[1]<=30)set('music_volume',+vol[1]/100);el('message').textContent=changed.length?'Applied '+changed.join('; '):'No supported commands recognized. Use the controls directly.';};
 form.onsubmit=async e=>{e.preventDefault();if(!valid()){el('message').textContent='Invalid range';return;}if(loadedRange!==key()&&dirty()){el('message').textContent='Reload words after changing the range before exporting corrections.';return;}const raw=Object.fromEntries(new FormData(form));raw.parent=jid;raw.instructions='';raw.caption_edits=loadedRange===key()?words.filter(w=>w.inputs.some((x,i)=>x.value!==w.initial[i])).map(w=>({segment:w.segment,word:w.word,text:w.inputs[0].value,start:Number(w.inputs[1].value),end:Number(w.inputs[2].value)})):[];const button=form.querySelector('button[type=submit]');button.disabled=true;try{const r=await fetch('/studio-edit-submit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(raw)});const result=await r.json();if(!r.ok)throw Error(result.message);location.href='/studio';}catch(err){el('message').textContent=err.message;button.disabled=false;}};
 updateRange();load();requestAnimationFrame(draw);
})();
'''

JOB_SCRIPT=r'''
(()=>{document.addEventListener('click',async e=>{const b=e.target.closest('button[data-job-action]');if(!b)return;const action=b.dataset.jobAction,id=b.dataset.job,token=b.dataset.token;if(!confirm(action==='delete'?'Permanently delete this local job and its clips?':action==='cancel'?'Request cancellation at the next processing stage?':'Retry this job without publishing?'))return;b.disabled=true;try{const r=await fetch('/studio-job-'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({job:id,token,authorized:'yes',confirm:id})});const result=await r.json();if(!r.ok)throw Error(result.message);location.reload();}catch(err){alert(err.message);b.disabled=false;}});})();
'''

JOB_SCRIPT+=r"""
(()=>{const f=document.querySelector('#brand-form');if(!f)return;const get=n=>f.elements.namedItem(n),el=id=>document.getElementById(id);let photo=null;const themes={midnight:['#101827','#fff','#82d9cf','#293c59'],plum:['#251432','#fff4fc','#e9a9ff','#5b3574'],ocean:['#062a37','#e8ffff','#67e8f9','#155567'],paper:['#f1eee6','#1b2636','#176b72','#c5d9db']};function update(){const [bg,fg,accent,av]=themes[get('theme').value];const card=el('brand-draft'),avatar=el('brand-avatar');card.style.background=bg;card.style.color=fg;avatar.style.background=av;el('brand-name').textContent=get('name').value||'Channel name';el('brand-cta').textContent=get('cta').value;el('brand-cta').style.color=accent;if(!photo)avatar.textContent=(get('name').value||'C')[0].toUpperCase();}f.addEventListener('input',update);get('photo').addEventListener('change',()=>{if(photo)URL.revokeObjectURL(photo);photo=null;const av=el('brand-avatar');av.replaceChildren();if(get('photo').files[0]){photo=URL.createObjectURL(get('photo').files[0]);const img=document.createElement('img');img.src=photo;img.alt='Profile preview';img.style.width='100%';img.style.height='100%';img.style.objectFit='cover';av.append(img);}update();});update();})();
"""
