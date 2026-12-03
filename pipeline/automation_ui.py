"""Local channel and source setup. Changes only an explicitly selected active profile.
No OAuth secrets are entered into or exposed by the web page.
"""
import copy
import html
import hmac
import json
import re
import threading
import uuid
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
from contextlib import ExitStack
import yaml
from pipeline.application_lock import ApplicationLock
from pipeline.source_config import SourceConfig,SourceConfigManager
from pipeline.automation_policy import limits
from pipeline.creator_settings import normalize

UC=re.compile(r'UC[A-Za-z0-9_-]{22}\Z')
SID=re.compile(r'[a-zA-Z0-9_-]{1,48}\Z')
MODES=('review','approved_private','automatic_private','automatic_public')
CATEGORIES=('general','gaming','podcast','irl','interview','educational','motivation','comedy')


def e(x): return html.escape(str(x if x is not None else ''),quote=True)
def options(values,selected=''):
    return ''.join(f'<option value="{e(v)}"'+(' selected' if v==selected else '')+f'>{e(v.replace("_"," "))}</option>' for v in values)
def bounded(raw,key,lo,hi,default):
    value=float(raw.get(key,default)); n=int(value)
    if value!=n: raise ValueError(f'{key} must be an integer')
    if not lo<=n<=hi: raise ValueError(f'{key} must be {lo}–{hi}')
    return n

def channel_id(raw):
    value=raw.strip()
    if UC.fullmatch(value): return value
    u=urlsplit(value)
    if u.scheme=='https' and u.hostname in ('www.youtube.com','youtube.com','m.youtube.com') and not u.username and not u.password and u.port is None and u.path.startswith('/channel/'):
        value=u.path.strip('/').split('/')[-1]
        if UC.fullmatch(value): return value
    raise ValueError('Enter a UC channel ID or https://www.youtube.com/channel/UC… URL')


def build_config(config,raw,verified):
    c=copy.deepcopy(config); yt=c.setdefault('youtube',{}); pub=c.setdefault('publishing',{}); mode=raw.get('mode','review')
    if mode not in MODES: raise ValueError('Invalid automation mode')
    cid=channel_id(raw.get('channel_id','')); name=raw.get('channel_name','').strip()[:100]
    if not name: raise ValueError('Channel display name required')
    language=raw.get('language','en').strip().lower()
    if language!='auto' and not re.fullmatch(r'[a-z]{2,3}',language): raise ValueError('Enter a Whisper language code such as en, hi, or auto')
    audience=raw.get('made_for_kids','no')
    if audience not in ('yes','no'): raise ValueError('Select the intended audience')
    if yt.get('expected_channel_id') and yt['expected_channel_id']!=cid: raise ValueError('This profile already targets another channel; create a separate profile to avoid cross-channel queue reuse')
    if mode!='review' and (verified!=cid or raw.get('confirm_upload')!='yes'): raise ValueError('Verify the connected channel and explicitly confirm uploading first')
    if mode=='automatic_public' and raw.get('confirm_public')!='yes': raise ValueError('Explicit public publishing consent required')
    privacy='public' if mode=='automatic_public' else 'private'
    lo=bounded(raw,'min_duration',30,120,30); hi=bounded(raw,'max_duration',lo,120,60)
    day=bounded(raw,'daily',1,20,3); interval=bounded(raw,'interval',1,168,4)
    category=raw.get('category','general')
    if category not in CATEGORIES: raise ValueError('Invalid default category')
    policy=c.setdefault('automation_policy',{}); policy.update(enabled=True,mode=mode,min_duration=lo,max_duration=hi,channel_name=name,category=category,language=language,hashtags=raw.get('hashtags','')[:400],description=raw.get('description','')[:1000])
    policy['public_channel_consent']=cid if mode=='automatic_public' else None
    if mode!='automatic_public' and 'lifecycle' in c: c['lifecycle'].update(schedule=False,schedule_channel=None)
    yt.update(expected_channel_id=cid,privacy_status=privacy,notify_subscribers=False,made_for_kids=audience=='yes')
    c.setdefault('transcription',{})['language']=language
    pub.update(enabled=True,auto_upload=mode!='review',auto_approve=False,max_uploads_per_day=day,upload_interval_hours=interval,privacy_status=privacy)
    c.setdefault('duplicates',{})['enabled']=True
    c.setdefault('pipeline',{})['version']='1.0.0-alpha'
    c.setdefault('orchestrator',{}).setdefault('services',{})['publishing_worker']=mode!='review'
    return c


def source_entry(raw,existing=None):
    sid=raw.get('source_id','').strip()
    if not SID.fullmatch(sid): raise ValueError('Source ID must use letters, numbers, hyphens or underscores')
    cid=channel_id(raw.get('source_channel','')); authorized=raw.get('reuse_authorized')=='yes'; enabled=raw.get('enabled')=='yes'
    if enabled and not authorized: raise ValueError('Enabled sources require confirmed reuse rights')
    s=dict(id=sid,name=raw.get('source_name','').strip()[:100],platform='youtube',enabled=enabled,channel_id=cid,channel_url='https://www.youtube.com/channel/'+cid,category=raw.get('source_category','general'),detector='v3',max_clips=bounded(raw,'max_clips',1,10,3),min_duration_seconds=bounded(raw,'source_min',30,14400,120),max_duration_seconds=14400,check_interval_seconds=bounded(raw,'check_interval',60,86400,300),reuse_authorized=authorized,source_credit=raw.get('source_credit','').strip()[:100] or None)
    SourceConfig(**s).validate()
    settings=normalize(dict(category=s['category'],layout=raw.get('layout','auto'),max_clips=s['max_clips'],min_duration=bounded(raw,'clip_min',30,120,30),max_duration=bounded(raw,'clip_max',30,120,60),facecam=raw.get('facecam','0.02,0.02,0.28,0.28'),auto_facecam=raw.get('auto_facecam','no')))
    # Keep normalized region in the input form expected by normalize on subsequent runs.
    if isinstance(settings.get('facecam'),(tuple,list)): settings['facecam']=','.join(map(str,settings['facecam']))
    return s,settings


def refresh(app,c):
    app.original=app.config_path.read_bytes(); app.config=c; app.pub=c.get('publishing',{}); app.proc=c.get('processing',{}); app.source=c.get('source_monitor',{}); app.orch=c.get('orchestrator',{}); app._studio=None


def write_yaml(path,obj):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        tmp.write_text(yaml.safe_dump(obj,sort_keys=False,allow_unicode=True),encoding='utf-8'); tmp.replace(path)
    finally: tmp.unlink(missing_ok=True)


def current_sources(app):
    path=Path(app.source.get('sources_file','sources.yaml'))
    if not path.exists(): return path,{'version':1,'sources':[]}
    SourceConfigManager(path).load()
    return path,yaml.safe_load(path.read_text(encoding='utf-8-sig'))


def apply(app,raw):
    if not app.allow_control: raise ValueError('Dashboard controls disabled')
    action=raw.get('action');
    if action=='oauth': return connect(app)
    if action=='emergency_stop':
        app.stop()
        # Disable new work and uploads even after a restart. External running services must be stopped separately.
    with app.control_lock,ExitStack() as stack:
        app._cleanup_exited()
        if app.child or app.original!=app.config_path.read_bytes(): raise ValueError('Stop automation and restart dashboard if configuration changed')
        stack.enter_context(ApplicationLock(app.orch.get('instance_lock','database/orchestrator.lock')))
        stack.enter_context(ApplicationLock(app.root/'data'/'creator_jobs'/'creator.lock'))
        stack.enter_context(ApplicationLock(app.pub.get('worker_lock','database/publishing_worker.lock')))
        if getattr(app,'oauth_running',False): raise ValueError('Wait for the local Google authorization window to finish')
        c=copy.deepcopy(app.config); path,sources=current_sources(app); changed_sources=False
        if action=='save_channel': c=build_config(c,raw,getattr(app,'verified_channel',None))
        elif action=='save_lifecycle':
            from pipeline.lifecycle import settings, schedule_enabled
            schedule=raw.get('schedule')=='yes'; cleanup=raw.get('cleanup')=='yes'
            cid=c.get('youtube',{}).get('expected_channel_id')
            if schedule and (getattr(app,'verified_channel',None)!=cid or not cid or raw.get('confirm_schedule')!='yes'):
                raise ValueError('Verify YouTube and confirm server-side public scheduling first.')
            if cleanup and raw.get('confirm_cleanup')!='yes': raise ValueError('Confirm verified media deletion.')
            c['lifecycle']=dict(schedule=schedule,cleanup=cleanup,protect=raw.get('protect')=='yes',
                publish_times=[x.strip() for x in raw.get('publish_times','10:00,14:00,18:00').split(',')],
                backlog_days=bounded(raw,'backlog_days',1,7,7),min_free_gb=bounded(raw,'min_free_gb',1,1000,20),
                max_media_gb=bounded(raw,'max_media_gb',1,1000,30),schedule_channel=cid if schedule else None)
            settings(c)
            if schedule and not schedule_enabled(c): raise ValueError('Select automatic_public and save channel settings first.')
            c.setdefault('pipeline',{})['version']='1.0.0-alpha'
        elif action=='backfill':
            if raw.get('confirm_backfill')!='yes': raise ValueError('Confirm historical processing explicitly.')
            from pipeline.backfill import promote
            selected=next((SourceConfig(**item) for item in sources['sources'] if item['id']==raw.get('source_id')),None)
            if selected is None: raise ValueError('Select a configured source.')
            count=bounded(raw,'backfill_limit',1,10,5)
            window=raw.get('backfill_window','latest')
            if window not in ('latest','7_days'): raise ValueError('Invalid backfill window.')
            ids=promote(c,app.registry,app.processing,selected,count,7 if window=='7_days' else None)
            return f'Backfill: {len(ids)} eligible baseline videos released to normal discovery. Start the orchestrator to process them. Existing jobs were not reset.'
        elif action=='cleanup_now':
            from pipeline.lifecycle import Cleanup,settings
            if not settings(c)['cleanup'] or raw.get('confirm_cleanup')!='yes': raise ValueError('Enable and explicitly confirm cleanup first.')
            if getattr(app,'verified_channel',None)!=c.get('youtube',{}).get('expected_channel_id'): raise ValueError('Verify YouTube first.')
            from pipeline.youtube_uploader import YouTubeUploader
            from pipeline.upload_recovery import UploadRecoveryManager
            uploader=YouTubeUploader(c.get('youtube',{})); uploader.connect()
            count=Cleanup(c,app.queue,UploadRecoveryManager(app.queue.database_path)).run(uploader.youtube)
            return f'Verified cleanup finished: {count} clip/archive files removed. Protected and unresolved files retained.'
        elif action=='save_source':
            s,t=source_entry(raw)
            from pipeline.creator_jobs import CreatorJobs,scoped,AUDIO,MEDIA
            j=CreatorJobs(app.root,app.config_path)
            for key,folder,ext in [('music','music',AUDIO),('brand','brands',{'.json'}),('outro','outros',MEDIA)]:
                if raw.get(key): t[key]=str(scoped(j.assets/folder,raw[key],ext))
            if raw.get('music_volume'):
                gain=float(raw['music_volume'])
                if not 0<=gain<=.3: raise ValueError('Music volume must be 0–30%')
                t['music_volume']=gain
            limits(c)
            if t['max_duration']<max(t['min_duration'],limits(c)[0]): raise ValueError('Source maximum is less than channel minimum')
            old=[x for x in sources['sources'] if x['id']==s['id']]
            # Rebinding an existing source ID could invalidate historical source authorization.
            if old and (old[0].get('channel_id')!=s['channel_id']): raise ValueError('Use a new source ID for a different source channel')
            sources['sources']=[x for x in sources['sources'] if x['id']!=s['id']]+[s]
            c.setdefault('creator_source_templates',{})[s['id']]=t; changed_sources=True
        elif action=='disable_source':
            found=False
            for s in sources['sources']:
                if s['id']==raw.get('source_id'): s.update(enabled=False,reuse_authorized=False); found=True
            if not found: raise ValueError('Source not found')
            changed_sources=True
        elif action=='enable_workflow':
            if raw.get('confirm_start')!='yes': raise ValueError('Explicit workflow confirmation required')
            cid=c.get('youtube',{}).get('expected_channel_id')
            if not cid or getattr(app,'verified_channel',None)!=cid: raise ValueError('Verify destination channel first')
            if not any(s.get('enabled') and s.get('reuse_authorized') for s in sources['sources']): raise ValueError('Add an enabled authorized source first')
            if c.get('automation_policy',{}).get('enabled') is not True: raise ValueError('Save channel settings first')
            c.setdefault('source_monitor',{})['enabled']=True
            c.setdefault('processing',{}).update(enabled=True,auto_enqueue=True,auto_process=True)
            c.setdefault('orchestrator',{})['enabled']=True
            c['orchestrator'].setdefault('services',{}).update(source_monitor=True,processing_scheduler=True,processing_worker=True,publishing_handoff=True,publishing_worker=c['publishing'].get('auto_upload') is True)
        elif action=='emergency_stop':
            c.setdefault('source_monitor',{})['enabled']=False
            c.setdefault('processing',{}).update(enabled=False,auto_enqueue=False,auto_process=False)
            c.setdefault('publishing',{}).update(auto_upload=False,auto_approve=False)
            c.setdefault('orchestrator',{})['enabled']=False
            c.setdefault('automation_policy',{}).update(mode='review',public_channel_consent=None)
            c.setdefault('lifecycle',{}).update(schedule=False,schedule_channel=None)
            c.setdefault('youtube',{})['privacy_status']='private'
            c['publishing']['privacy_status']='private'
        else: raise ValueError('Unknown automation action')
        previous=path.read_bytes() if path.exists() else None
        backup=app.root/'logs'/'automation_config_backups'/uuid.uuid4().hex
        backup.mkdir(parents=True,exist_ok=False)
        (backup/'config.yaml').write_bytes(app.original)
        if previous is not None: (backup/'sources.yaml').write_bytes(previous)
        if changed_sources: write_yaml(path,sources)
        try: write_yaml(app.config_path,c)
        except BaseException:
            if changed_sources:
                if previous is None: path.unlink(missing_ok=True)
                else: path.write_bytes(previous)
            raise
        refresh(app,c)
        return 'Saved. '+('Use Start configured orchestrator on the dashboard to launch.' if action=='enable_workflow' else 'Automation settings updated; no uploads were initiated by this action.')


def connect(app):
    with app.control_lock:
        if getattr(app,'oauth_running',False): raise ValueError('Authorization already running')
        if app.child or app.original!=app.config_path.read_bytes(): raise ValueError('Stop automation before connecting')
        yt=copy.deepcopy(app.config.get('youtube',{})); cid=yt.get('expected_channel_id')
        if not cid or not UC.fullmatch(cid): raise ValueError('Save the channel ID in review mode first')
        app.oauth_running=True; app.verified_channel=None; app.oauth_message='Checking local token or opening Google consent window…'
    def worker():
        try:
            from pipeline.youtube_auth import YouTubeAuth
            auth=YouTubeAuth(yt.get('client_secrets','credentials/client_secrets.json'),yt.get('token_path','credentials/token.json'))
            api=auth.authenticate(interactive=True)
            info=auth.get_channel_info(api)
            if info['channel_id']!=cid: raise ValueError('Channel mismatch; use the correct account/token or separate profile')
            app.verified_channel=cid; app.oauth_message='Verified: '+info['title']
        except Exception as exc:
            app.oauth_message='Connection failed: '+('channel mismatch' if isinstance(exc,ValueError) else type(exc).__name__)+'. Check local OAuth desktop credentials and account.'
        finally: app.oauth_running=False
    threading.Thread(target=worker,daemon=True).start()
    return 'Google authorization requested. Refresh this page for verification status.'


def handle(app,handler):
    if handler.headers.get('Content-Type','').split(';')[0]!='application/x-www-form-urlencoded': raise ValueError('Expected form')
    n=int(handler.headers.get('Content-Length','0'))
    if not 0<n<=16384: raise ValueError('Invalid form size')
    raw={k:v[-1] for k,v in parse_qs(handler.rfile.read(n).decode('utf-8'),max_num_fields=40,keep_blank_values=True).items()}
    if not hmac.compare_digest(raw.get('token',''),app.token): raise ValueError('Invalid confirmation token')
    return apply(app,raw)


def page(app):
    p=app.config.get('automation_policy',{}); yt=app.config.get('youtube',{}); pub=app.pub; _,data=current_sources(app)
    from pipeline.creator_jobs import CreatorJobs,AUDIO,MEDIA
    assets=CreatorJobs(app.root,app.config_path)
    token=f'<input type="hidden" name="token" value="{e(app.token)}">'; disabled='' if app.allow_control else ' disabled'
    def form(action,body): return f'<form method="post" action="/automation-setup">{token}<input type="hidden" name="action" value="{action}">{body}</form>'
    def inp(name,label,value='',kind='text',attrs=''): return f'<label>{e(label)}<input name="{name}" type="{kind}" value="{e(value)}" {attrs}></label>'
    def button(text): return f'<button{disabled}>{e(text)}</button>'
    def select(name,label,values,current): return f'<label>{e(label)}<select name="{name}">{options(values,current)}</select></label>'
    def asset(name,label,folder,ext): return f'<label>{e(label)}<select name="{name}"><option value="">None</option>{options(assets.choices(assets.assets/folder,ext))}</select></label>'
    channel=form('save_channel',inp('channel_name','Channel name',p.get('channel_name',''))+inp('channel_id','YouTube channel ID',yt.get('expected_channel_id',''))+select('category','Default niche',CATEGORIES,p.get('category','general'))+inp('language','Transcription language (en, hi, auto, etc.)',p.get('language','en'))+select('made_for_kids','Made for kids?',('no','yes'),'yes' if yt.get('made_for_kids') is True else 'no')+inp('hashtags','Default hashtags',p.get('hashtags',''))+inp('description','Description suffix',p.get('description',''))+select('mode','Mode',MODES,p.get('mode','review'))+inp('min_duration','Minimum content duration (seconds)',p.get('min_duration',30),'number','min="30" max="120" required')+inp('max_duration','Maximum content duration (seconds)',p.get('max_duration',60),'number','min="30" max="120" required')+inp('daily','Daily upload limit',pub.get('max_uploads_per_day',3),'number','min="1" max="20" required')+inp('interval','Minimum hours between uploads',pub.get('upload_interval_hours',4),'number','min="1" max="168" required')+'<label><input type="checkbox" name="confirm_upload" value="yes"> I explicitly authorize automated uploads to the verified channel.</label><label><input type="checkbox" name="confirm_public" value="yes"> I authorize PUBLIC publishing without per-video approval, including existing eligible approved queue items.</label>'+button('Save channel settings'))
    source=form('save_source',inp('source_id','Local source ID')+inp('source_name','Source display name')+inp('source_channel','Source channel UC ID / channel URL')+select('source_category','Source category',CATEGORIES,p.get('category','general'))+select('layout','Editing layout',('auto','gaming_split','blurred_background','smart_crop','center_crop','original'),'auto')+inp('facecam','Facecam x,y,w,h','0.02,0.02,0.28,0.28')+'<label><input type="checkbox" name="auto_facecam" value="yes"> Estimate facecam</label>'+inp('max_clips','Maximum clips per video',3,'number','min="1" max="10"')+inp('clip_min','Minimum clip seconds',30,'number','min="30" max="120"')+inp('clip_max','Maximum clip seconds',60,'number','min="30" max="120"')+inp('source_min','Minimum source video length',120,'number','min="30" max="14400"')+inp('check_interval','Monitoring interval seconds',300,'number','min="60" max="86400"')+asset('music','Licensed background music','music',AUDIO)+inp('music_volume','Music volume (0–0.30)',0.10,'number','min="0" max=".3" step=".01"')+asset('brand','Channel brand kit','brands',{'.json'})+asset('outro','Custom licensed outro','outros',MEDIA)+inp('source_credit','Source credit')+'<label><input type="checkbox" name="reuse_authorized" value="yes"> I own or have explicit permission to reuse this content.</label><label><input type="checkbox" name="enabled" value="yes"> Enable source</label>'+button('Save / update source'))
    rows=''.join('<tr><td>'+e(s['id'])+'</td><td>'+e(s['name'])+'</td><td>'+e(s.get('channel_id'))+'</td><td>'+e(s.get('category'))+'</td><td>'+e(s.get('enabled'))+' / '+e(s.get('reuse_authorized'))+'</td><td>'+form('disable_source',f'<input type="hidden" name="source_id" value="{e(s["id"])}">'+button('Disable / revoke'))+'</td></tr>' for s in data['sources'])
    choices=''.join(f'<option value="{e(s["id"])}">{e(s["name"])} ({e(s["id"])})</option>' for s in data['sources'] if s.get('enabled') and s.get('reuse_authorized'))
    backfill_section='<section id="backfill"><h2>5 · Historical content backfill</h2><p>Stop all workers first. Release previously baselined videos from an authorized source after fresh eligibility checks. New videos retain higher processing priority. Existing jobs, skipped and processed videos are not reset. This can lead to public scheduled uploads under the current automation settings.</p>'+form('backfill','<label>Authorized source<select name="source_id" required>'+choices+'</select></label>'+select('backfill_window','History window',('latest','7_days'),'latest')+inp('backfill_limit','Maximum historical videos',5,'number','min="1" max="10" required')+'<label><input type="checkbox" name="confirm_backfill" value="yes" required> I authorize processing these existing videos and publishing under my saved settings.</label>'+button('Queue historical videos'))+'<small>Only already registered baseline videos returned by current discovery are eligible. Start automation afterward. Repeating this action may select additional remaining baseline videos.</small></section>'
    from pipeline.lifecycle import settings,storage_stats,IST,utc
    from pipeline.upload_recovery import UploadRecoveryManager
    lc=settings(app.config); stats=storage_stats(app.config)
    def check(name,label,checked=False): return f'<label><input type="checkbox" name="{name}" value="yes" {"checked" if checked else ""}> {e(label)}</label>'
    lifecycle=form('save_lifecycle',check('protect','Pause automatic processing at storage limits',lc['protect'])+inp('min_free_gb','Minimum free disk (GiB)',lc['min_free_gb'],'number','min="1" max="1000"')+inp('max_media_gb','Media budget (GiB)',lc['max_media_gb'],'number','min="1" max="1000"')+check('cleanup','Remove verified uploaded automatic media',lc['cleanup'])+check('confirm_cleanup','I authorize irreversible deletion of verified automatic media only')+check('schedule','Schedule future public releases on YouTube',lc['schedule'])+inp('publish_times','Publishing times in IST (comma-separated HH:MM)',','.join(lc['publish_times']))+inp('backlog_days','Scheduling window (days)',lc['backlog_days'],'number','min="1" max="7"')+check('confirm_schedule','I authorize YouTube to publish scheduled videos while my computer is off')+button('Save storage & schedule'))
    recovery=UploadRecoveryManager(app.queue.database_path)
    slots=[]
    for row in recovery.get_states():
        if row.get('publish_at') and row.get('destination_channel_id')==yt.get('expected_channel_id'):
            slots.append((utc(row['publish_at']),row))
    schedule_rows=''.join(f'<tr><td>{e(r["queue_id"])}</td><td>{e(dt.astimezone(IST).strftime("%d %b %Y %H:%M IST"))}</td><td>{e(r["state"])} / {e("confirmed" if r.get("schedule_confirmed") else "unconfirmed")}</td><td>{e(r.get("youtube_video_id") or "—")}</td></tr>' for dt,r in sorted(slots,key=lambda x:x[0])[-100:])
    storage_section=f'<section id="storage"><h2>4 · Storage &amp; scheduled publication</h2><p>Tracked media: {e(stats["media_gb"])} GiB · minimum available across media drives: {e(stats["free_gb"])} GiB.</p><p>Cleanup only removes completed automatic workspace clips and matching archives after YouTube confirms processing. Manual clips, failed jobs, shared media and unverified history are retained. Limits pause new processing and check active processing periodically; they are not filesystem quotas.</p>{lifecycle}{form("cleanup_now",check("confirm_cleanup","Run verified cleanup now")+button("Clean up now (workers stopped)"))}<p>Scheduling uses private uploads with a future YouTube publication time. Existing upload rate limits still apply; raise the upload limit / reduce interval explicitly if you need to build a backlog faster. Stopping ClipForge does NOT cancel already scheduled YouTube publications; manage them in YouTube Studio.</p><table><tr><th>Queue ID</th><th>Reserved time</th><th>Local upload state</th><th>YouTube ID</th></tr>{schedule_rows}</table><small>Reservations are not proof of public visibility. Verify upcoming releases in YouTube Studio.</small></section>'
    return f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Automation setup</title><style>:root{{color-scheme:dark}}body{{font:15px system-ui;background:#0a101c;color:#e7edf8;max-width:1100px;margin:auto;padding:24px}}section{{background:#142035;border:1px solid #30445e;padding:20px;border-radius:12px;margin:16px 0}}label{{display:block;margin:10px 0}}input,select,button{{font:inherit;padding:8px;border:1px solid #536987;border-radius:6px;background:#0e192a;color:#fff}}input:not([type=checkbox]),select{{display:block;width:min(95%,540px)}}button{{background:#245e70;cursor:pointer}}a{{color:#8dc8ff}}td{{padding:8px}}table{{width:100%}}small{{color:#a7b9cf}}</style><body><h1>Automation &amp; channel management</h1><nav><a href="/">Dashboard</a> · <a href="/studio">Creator Studio</a> · <a href="/automation-setup">Refresh</a></nav><p>{e(getattr(app,'setup_message',''))}</p><section><h2>1 · Publishing destination</h2><p>Active profile: {e(app.channel)}. The channel ID is locked once saved to protect existing queue ownership. Public mode publishes eligible clips directly to YouTube; check your existing approved queue first.</p>{channel}<p>OAuth: {e(getattr(app,'oauth_message','Not verified in this dashboard session'))}</p>{form('oauth',button('Connect / verify YouTube account'))}<small>Place a Google OAuth desktop client JSON at the configured credential path before connecting. The local consent flow opens in a separate browser tab; no secrets are shown here.</small></section><section><h2>2 · Authorized sources</h2><p>Use the same source ID and channel ID to edit settings. Different source channels require a new ID. Stop all workers before making changes.</p>{source}<table><tr><th>ID</th><th>Name</th><th>Channel</th><th>Niche</th><th>Enabled / authorized</th><th>Action</th></tr>{rows}</table></section><section><h2>3 · Activate automation</h2><p>Review: generate and queue only. Approved private: upload approved clips privately. Automatic private: newly handed-off authorized clips are auto-approved; duplicates still require review. Automatic public: eligible clips are uploaded publicly without per-clip approval; duplicate review and authorization gates remain active.</p>{form('enable_workflow','<label><input type="checkbox" name="confirm_start" value="yes"> Enable configured monitoring and processing.</label>'+button('Enable workflow'))}<p>After enabling, use the main dashboard Start button. Initial monitoring establishes a baseline; only new eligible videos are processed.</p>{form('emergency_stop',button('Emergency stop &amp; disable automation'))}<small>Stops the dashboard-owned process and disables future work. Stop independently launched Task Scheduler instances separately.</small></section>{storage_section}{backfill_section}</body></html>'''
