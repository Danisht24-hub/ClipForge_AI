"""Shared navigation and lightweight live status for local profile dashboards."""
from datetime import datetime, timezone
from html import escape
from contextlib import closing
import sqlite3
import re
import shutil
from pathlib import Path
from pipeline.orchestrator_state import OrchestratorState

CSS = '''
/* ClipForge Studio: warm paper, ink and signal colours. */
:root{color-scheme:light;--cf-bg:#f5f0e5;--cf-card:#ffffff;--cf-line:#ded7c7;--cf-text:#171717;--cf-muted:#514d44;--cf-yellow:#f4c542;--cf-blue:#174da6;--cf-green:#166534;--cf-red:#a61f24}
html{scroll-behavior:auto;scroll-padding-top:112px;scrollbar-gutter:stable;background:var(--cf-bg)}
*{box-sizing:border-box}body{background:var(--cf-bg)!important;color:var(--cf-text)!important;font:15px/1.55 system-ui,-apple-system,sans-serif!important;max-width:1440px!important;margin:0 auto!important;padding:clamp(14px,2.5vw,36px)!important;overflow-wrap:anywhere}
h1,h2,h3,h4{color:var(--cf-text)!important;line-height:1.2}h1{font-size:clamp(27px,3vw,42px)!important;letter-spacing:-.045em;margin:8px 0 12px}h2{font-size:clamp(19px,1.8vw,24px)!important;letter-spacing:-.025em;margin:0 0 14px}h3{font-size:17px}p,small,label,.cf-sub{color:var(--cf-muted)!important}small,.cf-sub{font-size:13px;line-height:1.5}a{color:var(--cf-blue)!important;text-underline-offset:3px}a:hover{text-decoration:underline}span{color:inherit}
header:not(.cf-hero){margin-bottom:18px}header nav,body>nav:not(.cf-nav){padding:8px 0}header nav a,body>nav:not(.cf-nav) a{font-weight:600}
section{background:var(--cf-card)!important;border:1px solid var(--cf-line)!important;border-radius:16px!important;padding:clamp(16px,2.2vw,26px)!important;box-shadow:0 3px 12px #0000000a;min-width:0;scroll-margin-top:112px;margin:18px 0!important}
.cf-hero{background:#171717;border-radius:20px;padding:clamp(22px,3vw,40px);border-bottom:6px solid var(--cf-yellow);margin:0 0 18px;box-shadow:0 6px 20px #00000012}.cf-hero h1{color:#ffffff!important}.cf-hero p{color:#f5f0e5!important;max-width:85ch;margin-bottom:0}.eyebrow,.cf-hero .eyebrow{letter-spacing:.16em;font-size:12px;font-weight:800;color:#805800!important}.cf-hero .eyebrow{color:var(--cf-yellow)!important}
.cf-nav{position:sticky;top:0;z-index:40;display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:12px;background:#171717;border:1px solid #171717;border-radius:12px;margin-bottom:22px;box-shadow:0 5px 14px #00000020}.cf-nav a{color:#ffffff!important;font-size:13px;font-weight:600;text-decoration:none;padding:8px 10px;border-radius:7px}.cf-nav a:hover,.cf-nav a[aria-current=page]{background:var(--cf-yellow);color:#171717!important}.cf-profile{color:var(--cf-yellow)!important;font-weight:800;margin-right:8px}.cf-nav a:first-of-type{border:1px solid #ffffff45}
button,.cf-button,.refresh,.chip{cursor:pointer;background:var(--cf-yellow)!important;border:1px solid #b88d13!important;border-radius:9px;color:#171717!important;padding:10px 14px;min-height:40px;font:inherit;font-weight:700;text-decoration:none;display:inline-block;transition:background-color .16s,border-color .16s,box-shadow .16s,transform .16s}
button:hover,.cf-button:hover,.refresh:hover,.chip:hover{background:#ffda66!important;box-shadow:0 3px 10px #00000015;text-decoration:none}button:active,.cf-button:active{transform:translateY(1px)}button:disabled{opacity:.5;cursor:not-allowed;box-shadow:none}.refresh,.chip{background:#ffffff!important;color:var(--cf-blue)!important;border-color:#c6d5ec!important}.refresh:hover,.chip:hover{background:#e9f1ff!important}
form:has(input[name=action][value=start]) button,form:has(input[name=action][value=start_all]) button,form:has(input[name=action][value=resume]) button{background:var(--cf-green)!important;color:#ffffff!important;border-color:var(--cf-green)!important}form:has(input[name=action][value=start]) button:hover,form:has(input[name=action][value=start_all]) button:hover,form:has(input[name=action][value=resume]) button:hover{background:#124c27!important}
form:has(input[name=action][value=stop]) button,form:has(input[name=action][value=stop_all]) button,form:has(input[name=action][value=emergency_stop]) button{background:#ffffff!important;color:var(--cf-red)!important;border-color:#ce7779!important}form:has(input[name=action][value=stop]) button:hover,form:has(input[name=action][value=stop_all]) button:hover,form:has(input[name=action][value=emergency_stop]) button:hover{background:#fbe9e9!important}
input,select,textarea{background:#ffffff!important;color:var(--cf-text)!important;border:1px solid #aaa498!important;border-radius:8px!important;padding:9px!important;font:inherit;max-width:100%;transition:border-color .16s,box-shadow .16s}input:not([type=checkbox]):not([type=radio]):not([type=range]):not([type=hidden]),select,textarea{min-height:40px}input[type=range]{padding:0!important;accent-color:var(--cf-blue)}input[type=checkbox],input[type=radio],progress{accent-color:var(--cf-blue)}input::placeholder,textarea::placeholder{color:#6b665d}input:focus,select:focus,textarea:focus{border-color:var(--cf-blue)!important}a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible,summary:focus-visible{outline:3px solid #174da6;outline-offset:3px}.cf-nav a:focus-visible{outline-color:var(--cf-yellow)}
.cf-notice:not(:empty){position:sticky;top:74px;z-index:30;background:#fff0c3;color:#4d3600!important;border:1px solid #d3a823;padding:12px 15px;border-radius:10px}.note,#message,#caption-status{color:#805800!important}#live-status{color:var(--cf-blue)!important;font-weight:700}
table{border-collapse:collapse;width:100%}th,td{text-align:left;vertical-align:top;overflow-wrap:anywhere;border-bottom:1px solid var(--cf-line)!important;padding:10px!important}th{background:#eee8db!important;color:#403a30!important;font-size:12px;font-weight:800}tbody tr:nth-child(even){background:#faf8f3}tbody tr:hover{background:#fff3cd}section:has(table){overflow-x:auto}.counts div,.cf-metrics span{background:#f8f5ed!important;color:var(--cf-text)!important;border:1px solid var(--cf-line);padding:10px 12px;border-radius:9px}.counts strong,.cf-metrics strong{color:var(--cf-blue)!important}
.cf-live{border-radius:999px;display:inline-block;font-size:12px;font-weight:800;letter-spacing:.035em;padding:6px 12px;background:#ece9e1;color:#454139}.cf-live[data-state=running]{background:#e2f4e7;color:#166534;box-shadow:inset 0 0 0 1px #9bc9a7}.cf-live[data-state=starting],.cf-live[data-state=external]{background:#fff0c3;color:#694900}.cf-live[data-state=stale],.cf-live[data-state=degraded]{background:#fbe7e7;color:#a61f24}.cf-upload{color:#805800;font-size:13px;font-weight:800}.cf-metrics{display:flex;gap:8px;flex-wrap:wrap;margin:14px 0}.cf-cal{display:grid;gap:4px;margin:8px 0}.cf-cal span{color:#514d44;font-size:13px}.cf-cal [data-kind=confirmed]{color:var(--cf-green);font-weight:600}.cf-cal [data-kind=reserved]{color:#805800}.cf-cal-wrap{background:#f8f5ed;border:1px solid var(--cf-line);border-radius:10px;padding:12px;margin:12px 0}.cf-cal-wrap summary{cursor:pointer;color:var(--cf-blue);font-weight:700}.cf-errors:not(:empty){color:var(--cf-red)!important}
.cf-master-grid,.cf-music-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,380px),1fr));gap:18px;align-items:start}.cf-master-grid section{margin:0!important;border-top:4px solid var(--cf-yellow)!important}.cf-music-grid article{background:#f8f5ed;border:1px solid var(--cf-line);border-radius:12px;padding:14px;display:grid;gap:9px;min-width:0}.cf-tools{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:18px 0}.cf-tools form{margin:0}.cf-master-grid form{margin:4px 5px 4px 0}.cf-master-grid form:has(input[name=confirm]){display:block;margin-top:12px;padding-top:12px;border-top:1px solid var(--cf-line)}.cf-master-grid form:has(input[name=confirm]) label{margin-bottom:8px}.cf-master-grid section>p a{font-weight:600}
video,canvas{border-radius:10px;background:#171717}audio{width:100%;height:40px;color-scheme:light}.range{background:#ded7c7!important}#selected-range{background:var(--cf-yellow)!important}#layout-diagram{background:#eee8db!important;color:#171717!important;border-color:#a59b87!important}.word-scroll{border:1px solid var(--cf-line);border-radius:8px}.grid>*{min-width:0}
@media(max-width:760px){.cf-master-grid{grid-template-columns:1fr}.cf-nav{position:relative;gap:4px}.cf-nav a{padding:7px;font-size:12px}html{scroll-padding-top:12px}section{scroll-margin-top:12px;padding:15px!important}.cf-notice:not(:empty){position:static}button{max-width:100%;white-space:normal}.cf-tools{align-items:stretch}table{min-width:520px}.word-scroll table{min-width:0}.cf-hero{border-radius:14px}}
.cf-channel-heading{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}.cf-channel-heading h2{margin:0!important}.cf-heading-actions{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.cf-details-toggle{background:#fff!important;color:var(--cf-blue)!important;border-color:#c6d5ec!important;font-size:13px;padding:6px 10px;min-height:34px}.cf-details-toggle:hover{background:#e9f1ff!important}.cf-edit-link,.cf-detail-actions a{color:var(--cf-blue)!important;font-weight:700;text-decoration:none}.cf-oauth{padding:9px 12px;border:1px solid var(--cf-line);border-radius:9px;background:#f8f5ed;font-size:13px;font-weight:700}.cf-oauth[data-state=verified]{color:var(--cf-green)!important;background:#e2f4e7;border-color:#9bc9a7}.cf-oauth[data-state=mismatch],.cf-oauth[data-state=unverified],.cf-oauth[data-state=changed]{color:var(--cf-red)!important;background:#fbe7e7}.cf-channel-details{padding:12px;margin:12px 0;border:1px solid var(--cf-line);border-radius:10px;background:#f8f5ed}.cf-channel-details summary{color:var(--cf-blue);font-weight:750;cursor:pointer}.cf-detail-list{display:grid;grid-template-columns:minmax(115px,1fr) minmax(0,1.5fr);gap:0 14px;margin:12px 0}.cf-detail-list dt,.cf-detail-list dd{padding:7px 0;border-bottom:1px solid var(--cf-line);margin:0;overflow-wrap:anywhere}.cf-detail-list dt{font-weight:650;color:var(--cf-muted)}.cf-detail-actions{display:flex;flex-wrap:wrap;gap:8px 16px;margin:10px 0}.cf-create-profile{display:grid!important;grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr));gap:16px 24px;align-items:end;margin:0!important}.cf-create-profile label{display:flex;flex-direction:column;gap:8px;font-weight:650}.cf-create-profile input,.cf-create-profile select{width:100%}.cf-create-profile button{justify-self:start;align-self:end}
@media(max-width:500px){.cf-create-profile{grid-template-columns:1fr}.cf-detail-list{grid-template-columns:minmax(100px,1fr) minmax(0,1.3fr)}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}*{transition:none!important;animation:none!important}}
'''


def decorate(body,app,path):
    master=getattr(app,'master_url',None)
    links=[('Dashboard','/'),('Automation setup','/automation-setup'),('Instagram Reels','/automation-setup#instagram'),('Sources','/automation-setup#sources'),('Music','/automation-setup#music'),('Scheduling','/automation-setup#storage'),('Creator Studio','/studio')]
    if master: links.insert(0,('← Master Control',master))
    nav='<nav class="cf-nav" aria-label="ClipForge navigation"><span class="cf-profile">'+escape(str(app.channel))+'</span>'
    for title,url in links:
        active=' aria-current="page"' if path==url else ''
        nav+=f'<a href="{escape(url,quote=True)}"{active}>{escape(title)}</a>'
    nav+='</nav>'
    return body.replace('<body>','<body><style>'+CSS+'</style>'+nav+'<script src="/dashboard-actions.js" defer></script>',1)


def worker_status(app):
    try: state=OrchestratorState.read(app.orch.get('state_file','database/orchestrator_state.json')) or {}
    except (OSError,ValueError): state={}
    with app.control_lock:
        app._cleanup_exited()
        owned=bool(app.child and app.child.poll() is None)
        owned_pid=getattr(app.child,"pid",None) if owned else None
    age=None
    try:
        dt=datetime.fromisoformat(state.get('updated_at','').replace('Z','+00:00'))
        age=max(0,int((datetime.now(timezone.utc)-dt).total_seconds()))
    except (ValueError,TypeError,AttributeError): pass
    fresh=age is not None and age<=max(90,int(app.orch.get('poll_interval_seconds',2))*5)
    recorded=state.get('status','unknown')
    services={str(k):str(v.get('status','unknown')) for k,v in state.get('services',{}).items() if isinstance(v,dict)}
    bad=any(v in ('failed','error','restart_wait','backoff','unhealthy','startup_failed','shutdown_failed') for v in services.values())
    same_launch=state.get('pid')==owned_pid or bool(getattr(app,'launch_id',None) and state.get('master_launch_id')==app.launch_id)
    if recorded=='running' and fresh and owned and same_launch: status='degraded' if bad else 'running'
    elif owned: status='stale' if age is not None and not fresh else 'starting'
    elif recorded=='running' and fresh: status='external'
    elif recorded=='running': status='stale'
    elif not app.orch.get('enabled'): status='disabled'
    else: status='stopped'
    counts={}; processing={}; upcoming=[]; active=None; schedule=None; errors=[]
    now=datetime.now(timezone.utc)
    from pipeline.lifecycle import backlog_status, schedule_zone, utc
    ig_counts={}
    try:
        with closing(sqlite3.connect(Path(app.queue.database_path).resolve().as_uri()+'?mode=ro',uri=True,timeout=.35)) as con:
            counts=dict(con.execute('SELECT status,COUNT(*) FROM publishing_queue WHERE channel_id=? GROUP BY status',(app.channel,)).fetchall())
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='instagram_uploads'").fetchone():
                ig_counts=dict(con.execute('SELECT status,COUNT(*) FROM instagram_uploads WHERE channel_id=? GROUP BY status',(app.channel,)).fetchall())
            con.row_factory=sqlite3.Row
            rows=[]
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='upload_recovery'").fetchone():
                rows=[dict(row) for row in con.execute('SELECT queue_id,state,publish_at,schedule_confirmed,destination_channel_id FROM upload_recovery WHERE destination_channel_id=? AND publish_at IS NOT NULL',(app.config.get('youtube',{}).get('expected_channel_id'),))]
        if app.config.get('lifecycle',{}).get('schedule'):
            schedule=backlog_status(app.config,rows,app.config.get('youtube',{}).get('expected_channel_id'),now)
        for row in rows:
            stamp=utc(row['publish_at'])
            if stamp>now:
                upcoming.append({'id':row['queue_id'],'at':stamp.astimezone(schedule_zone(app.config)).strftime('%d %b %H:%M %Z'),'sort':stamp.isoformat(),'kind':'confirmed' if row['state']=='completed' and row['schedule_confirmed'] else 'reserved'})
        upcoming=sorted(upcoming,key=lambda r:r['sort'])[:21]
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError): errors.append('Publishing details unavailable')
    try:
        with closing(sqlite3.connect(Path(app.processing.database_path).resolve().as_uri()+'?mode=ro',uri=True,timeout=.35)) as con:
            processing=dict(con.execute('SELECT status,COUNT(*) FROM processing_jobs GROUP BY status').fetchall())
            job=con.execute("SELECT id,title,claim_token FROM processing_jobs WHERE status='running' ORDER BY id LIMIT 1").fetchone()
        if job:
            jid,title,token=job; stage='Preparing input'; detail='No stage recorded'
            if token and re.fullmatch(r'[a-zA-Z0-9_-]{1,100}',token):
                path=Path(app.proc.get('log_directory','logs/processing'))/f'job_{jid}_{token}.log'
                try:
                    with path.open('rb') as f:
                        f.seek(max(0,path.stat().st_size-65536)); tail=f.read(65536).decode('utf-8','replace')
                    hits=list(re.finditer(r'STAGE\s+([0-7])[^\r\n]*',tail))
                    if hits:
                        n=int(hits[-1][1]); stage=['Verify source','Extract audio','Transcribe','Detect highlights','Render clips','Generate metadata','Publishing handoff','Finalize'][n]; detail=f'Stage {n} of 7 (not percent elapsed)'
                        if 'Downloading video' in hits[-1][0]: stage='Download source'; detail='Preparing source media'
                        elif 'AI TRANSCRIPTION' in hits[-1][0]: stage='Transcribe'; detail='Loading model / starting transcription'
                        elif 'HIGHLIGHT' in hits[-1][0]: stage='Detect highlights'
                        elif 'AUDIO EXTRACTION' in hits[-1][0]: stage='Extract audio'
                        elif 'RENDER' in hits[-1][0]: stage='Render clips'
                    downloads=list(re.finditer(r'\[download\]\s+(\d+(?:\.\d+)?%)[^\r\n]*',tail))
                    trans=list(re.finditer(r'\[TRANSCRIPTION\]\s+(\d+%)[^\r\n]*',tail))
                    last_stage=hits[-1].start() if hits else -1
                    if downloads and downloads[-1].start()>last_stage and (not trans or downloads[-1].start()>trans[-1].start()):
                        stage='Download source'; detail=downloads[-1][0][:150]
                    if trans and trans[-1].start()>last_stage and (not downloads or trans[-1].start()>downloads[-1].start()):
                        stage='Transcribe'; detail=trans[-1][0][:150]
                    elif not hits and re.search(r'\[\d+\.\d+s - \d+\.\d+s\]',tail):
                        stage='Transcribe'; detail='Transcript segments being emitted (percentage unavailable)'
                    elif not hits and 'Analysed ' in tail: stage='Detect highlights'; detail='Visual feature analysis'
                except OSError: pass
            active={'id':jid,'title':str(title or 'Untitled')[:120],'stage':stage,'detail':detail}
    except (OSError,sqlite3.Error,ValueError): errors.append('Processing details unavailable')
    try: free_gb=round(shutil.disk_usage(app.root).free/1024**3,1)
    except OSError: free_gb=None
    from pipeline.continuous_flow import flow_warnings
    flow=flow_warnings(app,status,counts,processing,active,schedule,services)
    ig_cfg=app.config.get('instagram',{}) if isinstance(app.config,dict) else {}
    return {'flow_warnings':flow,'counts':counts,'ig_counts':ig_counts,'ig_enabled':ig_cfg.get('enabled') is True,'ig_auto_upload':ig_cfg.get('auto_upload') is True,'processing':processing,'active':active,'schedule':schedule,'upcoming':upcoming,'free_gb':free_gb,'errors':errors,'state':status,'heartbeat_seconds':age,'owned':owned,'recorded':recorded,'services':services,'enabled':bool(app.orch.get('enabled')),'uploads_paused':bool(app.config.get('editing_v12',{}).get('pause_uploads',True)),'auto_upload':app.pub.get('auto_upload') is True}


CSS += """
.cf-flow{background:#f8faf5;border:1px solid #b6cfb7;border-radius:10px;padding:12px;margin:12px 0}.cf-flow[data-state=warning]{background:#fff5d8;border-color:#dbaf43}.cf-flow[data-state=error]{background:#fbe7e7;border-color:#d88484}.cf-flow-title{font-weight:800}.cf-flow-list{display:grid;gap:6px;font-size:13px;margin:8px 0}.cf-flow-list span{overflow-wrap:anywhere}

.cf-yt-schedule{background:#f4faf4;border:1px solid #a6c6ac;border-radius:12px;padding:16px;margin:14px 0}.cf-yt-label{font-weight:800;color:#166534}.cf-yt-number{font-size:44px;font-weight:850;line-height:1.15;color:#166534;font-variant-numeric:tabular-nums}.cf-yt-schedule[data-state=stale],.cf-yt-schedule[data-state=partial],.cf-yt-schedule[data-state=unavailable]{background:#fff7df;border-color:#d3a823}.cf-yt-schedule[data-state=stale] .cf-yt-number,.cf-yt-schedule[data-state=partial] .cf-yt-number,.cf-yt-schedule[data-state=unavailable] .cf-yt-number{color:#805800}.cf-yt-note,.cf-yt-next{margin:5px 0}.cf-yt-list{display:grid;gap:6px;font-size:13px;margin:8px 0}.cf-yt-schedule summary{cursor:pointer;color:var(--cf-blue);font-weight:700}
"""

MASTER_JS = '''
document.addEventListener('click',event=>{const button=event.target.closest('.cf-details-toggle');if(!button)return;const detail=document.getElementById(button.getAttribute('aria-controls'));if(detail){detail.open=!detail.open;button.setAttribute('aria-expanded',String(detail.open));}});
document.addEventListener('toggle',event=>{if(!event.target.id)return;for(const button of document.querySelectorAll('.cf-details-toggle'))if(button.getAttribute('aria-controls')===event.target.id)button.setAttribute('aria-expanded',String(event.target.open));},true);
const preserveViewport=fn=>window.ClipForgeViewport?window.ClipForgeViewport.preserve(fn):fn();
async function refreshStatus(){
 try{
  if(document.hidden)return;
  const r=await fetch('/api/master-status',{cache:'no-store',signal:AbortSignal.timeout(8000)}); if(!r.ok)throw Error('status');
  const data=await r.json();
  preserveViewport(()=>{
  for(const card of document.querySelectorAll('[data-profile]')){
   const s=data[card.dataset.profile]; if(!s||card.dataset.lifecycle)continue;
   const identity=s.oauth; if(identity){card.querySelector('.cf-channel-name').textContent=identity.title;const o=card.querySelector('.cf-oauth');o.dataset.state=identity.state;o.textContent=identity.message+(identity.last_known?' · Last verified name (not current authorization)':'');}
   const igEl=card.querySelector('.cf-ig-status'); if(igEl&&s.instagram){igEl.dataset.state=s.instagram.state==='connected'?'verified':s.instagram.state;const lnk=igEl.querySelector('a');igEl.textContent='Instagram: '+s.instagram.message+' · ';if(lnk)igEl.append(lnk);}
   const privacy=card.querySelector('.cf-privacy-status');if(privacy&&s.privacy_notice)privacy.textContent=s.privacy_notice;
   const d=s.details;if(d){const yn=x=>x?'On':'Off';const val=x=>x===null||x===undefined?'Unknown':String(x);const fields=[['YouTube channel ID',identity?.channel_id||'Not configured'],['Last verified (UTC)',identity?.checked_at||'Not recorded'],['Mode',d.mode.replaceAll('_',' ')],['Automation enabled',yn(d.automation_enabled)],['Source monitoring',yn(d.monitoring)],['Processing',yn(d.processing)],['Automatic uploads',yn(d.auto_upload)],['Sources',val(d.authorized_sources)+' enabled / '+val(d.source_count)+' configured'],['Clip length',d.min_clip+'–'+d.max_clip+' seconds'],['Language',d.language],['Scheduled publication',yn(d.schedule)],['Publish times ('+(d.publish_timezone||'Asia/Kolkata')+')',d.publish_times.join(', ')||'Not set'],['Backlog',val(d.backlog_days)+' days'],['Scheduled upload limits',val(d.scheduled_upload_limit)+' / 24h · '+val(d.scheduled_upload_interval_minutes)+' min apart'],['Profile media stored',val(d.media_gib)+' GiB'],['Profile budget',val(d.media_budget_gib)+' GiB'],['Shared media used / budget',val(d.shared_media_used_gib)+' / '+val(d.shared_media_budget_gib)+' GiB'],['Disk free',val(s.free_gb)+' GiB'],['Minimum free disk',val(d.min_free_gib)+' GiB'],['Storage protection',yn(d.protect)],['Verified cleanup',yn(d.cleanup)],['Music',d.music+' · gain '+d.music_gain]];const list=card.querySelector('.cf-detail-list');const nodes=document.createDocumentFragment();for(const [key,value] of fields){const dt=document.createElement('dt');dt.textContent=key;const dd=document.createElement('dd');dd.textContent=value;nodes.append(dt,dd);}list.replaceChildren(nodes);}
   const badge=card.querySelector('.cf-live'); badge.dataset.state=s.state; badge.textContent=({running:'Running',starting:'Starting / awaiting heartbeat',external:'External heartbeat (not master-owned)',stale:'Stale / check worker',degraded:'Running · service issue',stopped:'Stopped',disabled:'Disabled'})[s.state]||s.state;
   card.querySelector('.cf-heartbeat').textContent='Heartbeat: '+(s.heartbeat_seconds===null?'not recorded':s.heartbeat_seconds+'s ago')+' · '+(s.owned?'master-owned process':'no master-owned process');
   card.querySelector('.cf-services').textContent=Object.entries(s.services).map(([k,v])=>k.replaceAll('_',' ')+': '+v).join(' · ')||'No service status recorded';
   const yt=s.youtube_schedule; const box=card.querySelector('.cf-yt-schedule'); if(yt&&box){box.dataset.state=yt.state;box.querySelector('.cf-yt-number').textContent=yt.count===null?'—':(yt.complete?'':'≥')+yt.count;box.querySelector('.cf-yt-note').textContent=(yt.state==='stale'?'Last known · ':yt.state==='partial'?'Partial scan · ':'')+yt.message+(yt.checked_at?' Checked '+new Date(yt.checked_at).toLocaleString('en-IN',{timeZone:'UTC'})+' UTC.':'')+(yt.refreshing?' Refreshing…':'');box.querySelector('.cf-yt-next').textContent=(yt.next_at?'Next: '+yt.next_at+' · ':'')+(yt.processing?'Scheduled but processing on YouTube: '+yt.processing+' · ':'')+(yt.processing_other?'Other YouTube processing: '+yt.processing_other+' · ':'')+(yt.remote_failed?'Remote failed/rejected: '+yt.remote_failed+' · ':'')+(s.schedule?'Local slot coverage: '+s.schedule.confirmed+'/'+s.schedule.target+' · '+s.schedule.open+' open · '+s.schedule.unconfirmed+' unconfirmed':'');const list=box.querySelector('.cf-yt-list');const items=document.createDocumentFragment();for(const row of yt.rows||[]){const line=document.createElement('span');line.textContent=row.at+' — '+row.title+(row.processing?' (processing)':'');items.append(line);}list.replaceChildren(items);if(!list.childNodes.length)list.textContent=yt.count===0&&yt.complete?'No future videos in last scan.':'No verified upcoming list available.';for(const row of yt.remote_attention||[]){const line=document.createElement('span');line.textContent='YouTube · '+row.status+' · '+row.title+' ('+row.id+')';list.append(line);}}
   const metrics=card.querySelector('.cf-metrics'); metrics.replaceChildren(); for(const [k,v] of Object.entries(s.counts)){const el=document.createElement('span');el.textContent=k.replaceAll('_',' ')+': '+v;metrics.append(el);} for(const [k,v] of Object.entries(s.ig_counts||{})){const el=document.createElement('span');el.textContent='IG '+k.replaceAll('_',' ')+': '+v;metrics.append(el);} if(!metrics.childNodes.length)metrics.textContent=(s.errors||[]).includes('Publishing details unavailable')?'Publishing queue temporarily unavailable':'No clips in this channel yet';
   card.querySelector('.cf-active').textContent=s.active?('Job #'+s.active.id+' · '+s.active.title+' — '+s.active.stage+' · '+s.active.detail):(s.processing.pending||s.processing.retry_wait?'Waiting for next processing job — see flow status':'Idle — no active processing job');
   card.querySelector('.cf-processing').textContent='Processing: '+Object.entries(s.processing).map(([k,v])=>k.replaceAll('_',' ')+': '+v).join(' · ')+' | Free disk: '+(s.free_gb===null?'unknown':s.free_gb+' GiB')+(d&&d.shared_media_used_gib!=null?' | Shared media: '+d.shared_media_used_gib+' / '+d.shared_media_budget_gib+' GiB':'');
   card.querySelector('.cf-schedule').textContent=s.schedule?(s.schedule.confirmed+' confirmed / '+s.schedule.target+' eligible slots · '+s.schedule.open+' open · '+s.schedule.unconfirmed+' unconfirmed'):'Scheduling disabled or unavailable';
   const calendar=card.querySelector('.cf-cal'); const fragment=document.createDocumentFragment(); for(const row of s.upcoming){const el=document.createElement('span');el.dataset.kind=row.kind;el.textContent=row.at+' · #'+row.id+' · '+(row.kind==='confirmed'?'recorded confirmed':'unconfirmed reservation');fragment.append(el);}calendar.replaceChildren(fragment);if(!calendar.childNodes.length)calendar.textContent='No local future reservations';
   const flow=card.querySelector('.cf-flow');if(flow){const warnings=s.flow_warnings||[];flow.dataset.state=warnings.some(w=>w.level==='error')?'error':warnings.some(w=>w.level==='warning')?'warning':'healthy';flow.querySelector('.cf-flow-title').textContent=warnings.some(w=>w.level!=='info')?'Flow warnings · '+warnings.filter(w=>w.level!=='info').length:warnings.length?'Flow · informational status':'Flow · no detected blocker';const items=document.createDocumentFragment();for(const w of warnings){const node=document.createElement('span');node.textContent=w.stage+' — '+w.reason;items.append(node);}flow.querySelector('.cf-flow-list').replaceChildren(items);}
   card.querySelector('.cf-errors').textContent=s.errors.join(' · ');
   card.querySelector('.cf-upload').textContent=s.uploads_paused?'Uploads PAUSED':s.auto_upload?'Upload gate OPEN · eligibility checks apply':'Automatic uploads OFF';
  }
  document.querySelector('#live-status').textContent='Live status · updated '+new Date().toLocaleTimeString();
  });
 }catch(e){preserveViewport(()=>{document.querySelector('#live-status').textContent='Live status unavailable · retrying'; for(const b of document.querySelectorAll('.cf-live')){b.dataset.state='stale';b.textContent='Status unavailable';}for(const b of document.querySelectorAll('.cf-yt-schedule')){b.dataset.state='stale';b.querySelector('.cf-yt-note').textContent='Dashboard connection lost; count is not current.';}});}
 finally{setTimeout(refreshStatus,4000);}
}
refreshStatus();
'''


# Same-origin progressive enhancement; native forms remain the fallback.
ACTION_JS = r'''
(() => {
  'use strict';
  if (window.ClipForgeViewport) return;
  const pageURL = new URL(location.href);
  const KEY = 'clipforge:action-return:v2';
  const master = !!document.querySelector('.cf-master-grid');
  const standard = new Set(['/action','/automation-setup']);
  const studio = new Set(['/studio-submit','/studio-asset','/studio-brand']);
  let busy = false;
  const dirty = new WeakSet();
  document.addEventListener('input', e => { if(e.target.form) dirty.add(e.target.form); });
  function toast(message,error=false) {
    if(!message) return;
    let box=document.getElementById('cf-action-toast');
    if(!box){box=document.createElement('aside');box.id='cf-action-toast';const text=document.createElement('div');text.className='cf-action-text';const close=document.createElement('button');close.type='button';close.textContent='Dismiss';close.addEventListener('click',()=>box.remove());box.append(text,close);document.body.append(box);}
    box.setAttribute('role',error?'alert':'status');box.dataset.error=String(error);box.querySelector('.cf-action-text').textContent=message;
  }
  function key(el){
    if(!el)return null;
    if(el.id)return ['id',el.id];
    if(el.matches('[data-clip-row]'))return ['clip',el.dataset.clipRow];
    if(el.matches('[data-profile]'))return ['profile',el.dataset.profile];
    if(el.matches('form')){
      const fields=['action','profile','id','source_id','editing_source'].map(n=>el.elements.namedItem(n)?.value||'');
      return ['form',el.getAttribute('action')||'',...fields];
    }
    if(el.matches('section'))return ['section',el.querySelector('h2')?.textContent.trim().replace(/\s*\(\d+\)$/,'')||''];
    return null;
  }
  function find(k,root=document){
    if(!k)return null;
    return [...root.querySelectorAll('form,section,[data-clip-row],[data-profile],[id]')].find(el=>JSON.stringify(key(el))===JSON.stringify(k))||null;
  }
  function visible(el){if(!el)return false;const r=el.getBoundingClientRect();return r.bottom>0&&r.top<innerHeight&&r.width>0&&r.height>0;}
  function capture(preferred){
    const focus=document.activeElement?.closest('form');
    const choices=[...document.querySelectorAll('form,[data-clip-row],section')].filter(visible);
    const anchor=visible(preferred)?preferred:visible(focus)?focus:choices.sort((a,b)=>Math.abs(a.getBoundingClientRect().top-innerHeight/2)-Math.abs(b.getBoundingClientRect().top-innerHeight/2))[0];
    const section=anchor?.closest('section'),row=anchor?.closest('[data-clip-row]');
    return {y:scrollY,x:scrollX,key:key(anchor),offset:anchor?.getBoundingClientRect().top,el:anchor,row:key(row),rowOffset:row?.getBoundingClientRect().top,section:key(section),sectionOffset:section?.getBoundingClientRect().top};
  }
  function position(state){
    const anchor=state.el?.isConnected?state.el:find(state.key);
    const section=find(state.section),row=find(state.row);
    const y=anchor&&Number.isFinite(state.offset)?scrollY+anchor.getBoundingClientRect().top-state.offset:row&&Number.isFinite(state.rowOffset)?scrollY+row.getBoundingClientRect().top-state.rowOffset:section&&Number.isFinite(state.sectionOffset)?scrollY+section.getBoundingClientRect().top-state.sectionOffset:state.y;
    window.scrollTo({top:Math.max(0,y),left:state.x||0,behavior:'instant'});
  }
  function detailKey(el,i){const container=el.closest('[data-profile],section');return JSON.stringify([key(container),el.id||[...((container||document).querySelectorAll('details'))].indexOf(el),el.querySelector('summary')?.textContent.trim()]);}
  function detailsState(){return [...document.querySelectorAll('details')].map((el,i)=>[detailKey(el,i),el.open]);}
  function restoreDetails(saved){const map=new Map(saved);[...document.querySelectorAll('details')].forEach((el,i)=>{const k=detailKey(el,i);if(map.has(k))el.open=map.get(k);});}
  function preserve(fn,preferred){const state=capture(preferred);try{return fn();}finally{position(state);}}
  window.ClipForgeViewport={preserve,version:2};
  document.documentElement.dataset.cfActions='v2';
  document.title += ' · UX 1.6.2';
  function saveNative(form,path){
    try { const s=capture(form);delete s.el;sessionStorage.setItem(KEY,JSON.stringify({path,at:Date.now(),state:s,details:detailsState()}));history.scrollRestoration='manual'; }catch(_){}
  }
  function restoreNative(){
    let s;try{s=JSON.parse(sessionStorage.getItem(KEY)||'null');sessionStorage.removeItem(KEY);}catch(_){return;}
    if(!s||s.path!==pageURL.pathname||Date.now()-s.at>900000)return;
    history.scrollRestoration='manual';restoreDetails(s.details);
    const finish=()=>requestAnimationFrame(()=>{position(s.state);history.scrollRestoration='auto';});position(s.state);if(document.readyState==='complete')finish();else window.addEventListener('load',finish,{once:true});
    const msg=document.querySelector('#cf-action-result,.cf-notice,p.note[role=status],p.note')?.textContent.trim();if(msg)toast(msg,/refused|failed|error|invalid/i.test(msg));
  }
  restoreNative();
  // Native Studio forms deliberately retain their existing file submission and editor scripts.
  function errorText(message){return /refused|failed|error|invalid|no change/i.test(message);}
  function updateFromHTML(html,form,creating,responseURL){
    const next=new DOMParser().parseFromString(html,'text/html');
    const selector=master?'#cf-action-result':pageURL.pathname==='/automation-setup'?'.cf-notice':'p.note[role=status],p.note';
    const message=next.querySelector(selector)?.textContent.trim();
    if(!next.querySelector(selector))throw Error('Unexpected dashboard response');
    const saved=detailsState();
    preserve(()=>{
      if(creating){
        const grid=document.querySelector('.cf-master-grid'), fresh=next.querySelector('.cf-master-grid');if(!grid||!fresh)throw Error('Missing channel list');
        const incoming=[...fresh.querySelectorAll('[data-profile]')];
        for(const old of [...grid.querySelectorAll('[data-profile]')]){
          const replacement=find(key(old),fresh);
          if(!replacement)old.remove();
          else if(old.dataset.lifecycle!==replacement.dataset.lifecycle)old.replaceWith(document.importNode(replacement,true));
        }
        for(const card of incoming)if(!find(key(card),grid))grid.append(document.importNode(card,true));
        const oldPanel=document.getElementById('cf-source-transfer'),newPanel=next.getElementById('cf-source-transfer');
        if(oldPanel&&newPanel){oldPanel.replaceWith(document.importNode(newPanel,true));restoreDetails(saved);}
      }else{
        const submitted=form.closest('section');
        const existing=[...document.querySelectorAll('body > section')];
        for(const old of existing){
          // Never discard unsaved edits in an unrelated settings form.
          if(old!==submitted&&[...old.querySelectorAll('form')].some(f=>dirty.has(f)))continue;
          const replacement=find(key(old),next);
          if(replacement&&replacement.matches('section')){
            const fresh=document.importNode(replacement,true);
            for(const draft of old.querySelectorAll('form')){if(draft===form||!dirty.has(draft))continue;const dest=find(key(draft),fresh);if(dest?.matches('form'))dest.replaceWith(draft);}
            old.replaceWith(fresh);
          }
        }
        restoreDetails(saved);
        if(responseURL&&pageURL.pathname==='/automation-setup'){
          const u=new URL(responseURL,pageURL);if(u.origin===pageURL.origin&&u.pathname===pageURL.pathname){history.replaceState(history.state,'',u.pathname+u.search+u.hash);}
        }
      }
    },form);
    toast(message||'Action recorded. Check the updated section.',errorText(message||''));
  }
  document.addEventListener('submit',async event=>{
    const form=event.target;
    if(event.defaultPrevented||!(form instanceof HTMLFormElement)||form.method.toLowerCase()!=='post'||(form.target&&form.target!=='_self'))return;
    const url=new URL(form.getAttribute('action')||(master?'/':pageURL.href),pageURL);url.hash='';
    if(url.origin!==pageURL.origin)return;
    const action=form.elements.namedItem('action')?.value;
    if(studio.has(url.pathname)){saveNative(form,'/studio');return;}
    const masterAction=master&&url.pathname==='/'&&!!action;
    if(!masterAction&&!standard.has(url.pathname))return;
    event.preventDefault();
    if(busy){toast('An action is already in progress. Please wait for its result.');return;}
    if(masterAction&&action==='delete'&&!window.confirm('Permanently delete this local automation profile, its credentials, media and history? This cannot be undone. YouTube videos and schedules will remain.'))return;
    if(masterAction&&action==='privacy_disconnect'&&!window.confirm('Remove this profile’s saved local authorization token and pause uploads? Remote Google access and scheduled videos are unchanged.'))return;
    busy=true;
    const submitter=event.submitter;
    const data=new URLSearchParams(new FormData(form));
    if(submitter?.name)data.append(submitter.name,submitter.value);
    const creating=masterAction&&['create','archive','restore','delete','source_transfer'].includes(action);
    const jsonMode=masterAction&&!creating;
    const headers=jsonMode?{'Accept':'application/json','X-ClipForge-Action':'1'}:{'Accept':'text/html'};
    if(submitter)submitter.disabled=true;
    form.setAttribute('aria-busy','true');toast('Working…');
    try{
      const response=await fetch(url.href,{method:'POST',body:data,headers,credentials:'same-origin',redirect:jsonMode?'error':'follow'});
      if(jsonMode&&response.headers.get('Content-Type')?.includes('application/json')){
        const result=await response.json();toast(result.message||'Action finished; check live status.',!response.ok||result.ok===false);
      }else if(!response.ok){toast('Request refused or failed ('+response.status+'). Check the current status before retrying.',true);}
      else if(!jsonMode&&response.headers.get('Content-Type')?.includes('text/html')){
        updateFromHTML(await response.text(),form,creating,response.url);dirty.delete(form);
      }else throw Error('Unexpected response');
    }catch(_){toast('Action result could not be confirmed. Check live status before trying again.',true);}
    finally{busy=false;form.removeAttribute('aria-busy');if(submitter)submitter.disabled=false;}
  });
})();
'''

CSS += """
#cf-action-toast{position:fixed;right:16px;bottom:16px;z-index:1000;display:flex;align-items:center;gap:12px;max-width:min(480px,calc(100vw - 32px));padding:12px 16px;background:#fffdf6;color:#171717;border:2px solid #166534;border-radius:12px;box-shadow:0 6px 22px #0003}#cf-action-toast[data-error=true]{border-color:#a61f24}#cf-action-toast .cf-action-text{min-width:0;overflow-wrap:anywhere;max-height:40vh;overflow:auto}#cf-action-toast button{flex:none;font-size:13px}
"""


# V1.9 presentation-only overrides. Existing navigation and scripts are unchanged.
from pipeline.ui_theme import STUDIO_CSS
CSS += STUDIO_CSS
