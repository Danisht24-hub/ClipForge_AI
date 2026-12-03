"""Bounded, sanitized stage information; do not expose raw logs or credentials."""
import re
from pathlib import Path


def progress(work, status):
    if status not in ('pending', 'running'):
        return status.replace('_',' ').title(), 'See result below'
    path=Path(work)/'worker.log'
    try:
        with path.open('rb') as f:
            f.seek(max(0,path.stat().st_size-65536)); text=f.read(65536).decode('utf-8','replace')
    except OSError:
        return 'Queued', 'Waiting for worker log'
    stages=list(re.finditer(r'STAGE\s+([1-7])\s+[^\r\n]+',text))
    stage=int(stages[-1][1]) if stages else 0
    names={1:'Audio extraction',2:'Transcription',3:'Highlight detection',4:'Rendering',5:'Metadata',6:'Publishing queue',7:'Finalizing'}
    if stage==3:
        frames=re.findall(r'Analysed (\d+) frames',text)
        return names[stage], (frames[-1]+' sampled frames' if frames else 'Scoring candidates')
    if stage==4 or (not stage and 'frame=' in text):
        clips=re.findall(r'Rendering highlight #(\d+)',text)
        times=re.findall(r'time=(\d+:\d+:\d+\.\d+)',text)
        return 'Rendering', ('Clip '+clips[-1]+' · ' if clips else '')+('encoded '+times[-1] if times else 'Preparing output')
    return names.get(stage,'Preparing input'), 'Stage '+str(stage)+' of 7' if stage else 'No stage recorded yet'

SCRIPT=r'''
(()=>{
 const jobs=document.querySelector('#creative-jobs'); let last='';
 async function poll(){try{const r=await fetch('/studio-jobs',{cache:'no-store'});if(!r.ok)return;const html=await r.text();if(html!==last && ![...jobs.querySelectorAll('video')].some(v=>!v.paused||v.currentTime>0)){jobs.innerHTML=html;last=html;}}catch(e){}finally{setTimeout(poll,3000);}}
 if(jobs)poll();
 const field=n=>document.querySelector('[name="'+n+'"]');
 const diagram=document.querySelector('#layout-diagram'),note=document.querySelector('#layout-note');
 function layout(){let m=field('layout').value;if(m==='auto')m=({gaming:'gaming_split',podcast:'blurred_background',vlog:'smart_crop',irl:'smart_crop',interview:'blurred_background',educational:'original'})[field('category').value]||'auto';diagram.textContent=({gaming_split:'FACECAM\n────────\nGAMEPLAY',blurred_background:'BLUR\n────────\nVIDEO\n────────\nCAPTIONS',smart_crop:'SUBJECT\n\nFULL SCREEN',center_crop:'CENTER\nCROP',original:'SOURCE\nFRAME',auto:'AUTO'})[m];note.textContent=m.replaceAll('_',' ');}
 field('layout').addEventListener('change',layout);field('category').addEventListener('change',layout);layout();
 const panel=document.querySelector('#crop-panel'),v=document.querySelector('#crop-video'),c=document.querySelector('#crop-canvas'),msg=document.querySelector('#crop-msg');let objectUrl=null,start=null;
 let sequence=0, fallback=null;
 v.addEventListener('loadstart',()=>{msg.textContent='Preparing video preview. Large or incompatible files may need conversion.';});
 v.addEventListener('loadeddata',()=>{msg.textContent='Preview ready. Pause and select Draw rectangle.';});
 v.addEventListener('error',()=>{if(fallback){const fn=fallback;fallback=null;fn();}else{msg.textContent='Video preview could not load. Check the selected source and FFmpeg installation.';}});
 document.querySelector('#crop-open').onclick=()=>{const run=++sequence; panel.hidden=false;c.style.pointerEvents='none';fallback=null;v.pause();v.removeAttribute('src');v.load();if(objectUrl){URL.revokeObjectURL(objectUrl);objectUrl=null;}let type=field('source_type').value;
 const set=(url)=>{if(run!==sequence)return;v.src=url;v.load();};
 if(type==='upload'&&field('video').files[0]){const file=field('video').files[0];objectUrl=URL.createObjectURL(file);fallback=async()=>{try{if(!field('authorized').checked)throw Error('Confirm reuse rights, then reopen preview for this file.');msg.textContent='Converting uploaded video to a browser-compatible preview…';const r=await fetch('/studio-upload-preview',{method:'POST',headers:{'X-ClipForge-Token':field('token').value,'X-ClipForge-Rights':'yes','X-ClipForge-Extension':'.'+file.name.split('.').pop().toLowerCase()},body:file});const data=await r.json();if(!r.ok)throw Error(data.message);set('/studio-upload-preview-file?name='+encodeURIComponent(data.name));}catch(err){if(run===sequence)msg.textContent=err.message;}};set(objectUrl);}
 else if(type==='local'&&field('local').value){const url='/studio-input-preview?name='+encodeURIComponent(field('local').value);fallback=()=>set(url+'&compat=1');set(url);}
 else if(type==='regenerate'&&field('parent').value){const url='/studio-job-source?job='+encodeURIComponent(field('parent').value);fallback=()=>set(url+'&compat=1');set(url);}
 else {msg.textContent=type==='youtube'?'YouTube preview is available after the authorized video has been processed. Then choose Regenerate from completed job.':'Select a local, uploaded, or completed-job video first.';return;}msg.textContent='Preparing preview…';};
 document.querySelector('#crop-draw').onclick=()=>{if(!v.videoWidth){msg.textContent='The video must load before drawing.';return;}v.pause();c.width=v.videoWidth;c.height=v.videoHeight;c.style.height=v.clientHeight+'px';c.style.pointerEvents='auto';msg.textContent='Drag across the facecam.';};
 document.querySelector('#crop-play').onclick=()=>{c.style.pointerEvents='none';start=null;};
 function pos(e){const r=c.getBoundingClientRect(),scale=Math.min(r.width/v.videoWidth,r.height/v.videoHeight),w=v.videoWidth*scale,h=v.videoHeight*scale;return [Math.max(0,Math.min(1,(e.clientX-r.left-(r.width-w)/2)/w)),Math.max(0,Math.min(1,(e.clientY-r.top-(r.height-h)/2)/h))];}
 function box(e){const end=pos(e);return [Math.min(start[0],end[0]),Math.min(start[1],end[1]),Math.abs(end[0]-start[0]),Math.abs(end[1]-start[1])];}
 c.onpointerdown=e=>{start=pos(e);c.setPointerCapture(e.pointerId);};
 c.onpointermove=e=>{if(!start)return;const [x,y,w,h]=box(e),ctx=c.getContext('2d');ctx.clearRect(0,0,c.width,c.height);ctx.strokeStyle='#7fffd4';ctx.lineWidth=2;ctx.strokeRect(x*c.width,y*c.height,w*c.width,h*c.height);};
 c.onpointerup=e=>{if(!start)return;const b=box(e);start=null;if(b[2]<.02||b[3]<.02){msg.textContent='Rectangle too small.';return;}field('facecam').value=b.map(x=>x.toFixed(5)).join(',');field('layout').value='gaming_split';layout();msg.textContent='Facecam selected: '+field('facecam').value;};
})();
'''
