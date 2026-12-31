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
from urllib.parse import urlsplit,parse_qs,unquote
from contextlib import ExitStack
import yaml
from pipeline.application_lock import ApplicationLock
from pipeline.source_config import SourceConfig,SourceConfigManager
from pipeline.automation_policy import limits
from pipeline.creator_settings import normalize
from pipeline.channel_connection import start_verification, verified_destination, connection_status

UC=re.compile(r'UC[A-Za-z0-9_-]{22}\Z')
SID=re.compile(r'[a-zA-Z0-9_-]{1,48}\Z')
MODES=('review','approved_private','automatic_private','automatic_public')
CATEGORIES=('general','gaming','podcast','irl','interview','educational','motivation','comedy')
LANGUAGES=('auto','en','hi')


def e(x): return html.escape(str(x if x is not None else ''),quote=True)
def options(values,selected=''):
    return ''.join(f'<option value="{e(v)}"'+(' selected' if v==selected else '')+f'>{e(v.replace("_"," "))}</option>' for v in values)
def bounded(raw,key,lo,hi,default):
    import math
    raw_val=raw.get(key)
    val_str=default if raw_val is None or str(raw_val).strip()=='' else raw_val
    value=float(val_str)
    if not math.isfinite(value): raise ValueError(f'{key} must be finite')
    n=int(value)
    if value!=n: raise ValueError(f'{key} must be an integer')
    if not lo<=n<=hi: raise ValueError(f'{key} must be {lo}–{hi}')
    return n

def channel_id(raw):
    value=raw.strip()
    if UC.fullmatch(value): return value
    u=urlsplit(value)
    if u.scheme=='https' and u.netloc.lower() in ('www.youtube.com','youtube.com','m.youtube.com'):
        parts=u.path.strip('/').split('/')
        if len(parts) in (2,3) and parts[0]=='channel' and UC.fullmatch(parts[1]) and (len(parts)==2 or parts[2] in ('videos','streams','shorts','featured','playlists','community','about','live')):
            return parts[1]
    raise ValueError('Enter a UC channel ID or https://www.youtube.com/channel/UC… URL')


def source_reference(raw):
    """Return a canonical ID or an exact handle/username lookup; no arbitrary URL fetches."""
    value=raw.strip()
    if not value or len(value)>1024: raise ValueError('Enter a YouTube channel URL or @handle.')
    if value.startswith(('youtube.com/','www.youtube.com/','m.youtube.com/')): value='https://'+value
    try: return 'id',channel_id(value)
    except ValueError: pass
    if value.startswith('@'):
        parts=[value]
    else:
        u=urlsplit(value)
        if u.scheme!='https' or u.netloc.lower() not in ('www.youtube.com','youtube.com','m.youtube.com'):
            raise ValueError('Use a YouTube channel URL, not a video, playlist or external URL.')
        parts=u.path.strip('/').split('/')
        if parts[-1] in ('videos','streams','shorts','featured','playlists','community','about','live'): parts.pop()
    if len(parts)==1 and parts[0].startswith('@'): kind='forHandle'; key=unquote(parts[0])
    elif len(parts)==2 and parts[0]=='user': kind='forUsername'; key=unquote(parts[1])
    else: raise ValueError('Use a UC channel link or @handle. Old /c/ aliases are ambiguous; copy the current @handle from YouTube.')
    body=key[1:] if kind=='forHandle' else key
    if not 1<=len(body)<=100 or not all(ch.isalnum() or ch in '._-·' for ch in body):
        raise ValueError('Invalid YouTube handle or username.')
    return kind,key


def resolve_source_reference(app, raw):
    kind,value=source_reference(raw)
    if kind=='id': return value,None
    # Read-only exact lookup, using this profile's already verified grant.
    # No interactive browser and no saving a token from an unverified identity.
    if not verified_destination(app): raise ValueError('Connect / verify this destination first, or use a UC channel URL.')
    from pipeline.youtube_auth import YouTubeAuth
    from pipeline.oauth_errors import describe, AuthFailure
    yt=app.config.get('youtube',{})
    class ReadOnlyAuth(YouTubeAuth):
        def save_credentials(self,credentials): pass
    api=None
    try:
        auth=ReadOnlyAuth(app.root/Path(yt.get('client_secrets','credentials/client_secrets.json')),app.root/Path(yt.get('token_path','credentials/token.json')))
        api=auth.authenticate(interactive=False)
        if auth.get_channel_info(api).get('channel_id')!=yt.get('expected_channel_id'):
            raise AuthFailure('mismatch')
        items=api.channels().list(part='id,snippet',**{kind:value}).execute().get('items',[])
    except Exception as exc:
        raise ValueError('Source channel lookup failed: '+describe(exc)[1]) from None
    finally:
        if api is not None and hasattr(api,'close'): api.close()
    if not isinstance(items,list) or len(items)!=1 or not isinstance(items[0],dict) or not UC.fullmatch(str(items[0].get('id',''))):
        raise ValueError('No unique matching YouTube channel. Check the handle or enter a UC channel URL.')
    return items[0]['id'],str(items[0].get('snippet',{}).get('title') or '')[:100]


def build_config(config,raw,verified):
    c=copy.deepcopy(config); yt=c.setdefault('youtube',{}); pub=c.setdefault('publishing',{}); mode=raw.get('mode','review')
    if mode not in MODES: raise ValueError('Invalid automation mode')
    cid=channel_id(raw.get('channel_id','')); name=raw.get('channel_name','').strip()[:100]
    if not name: raise ValueError('Channel display name required')
    language=raw.get('language','auto').strip().lower()
    if language in ('original','detect','autodetect',''): language='auto'
    elif language=='english': language='en'
    elif language=='hindi': language='hi'
    if language not in LANGUAGES and not re.fullmatch(r'[a-z]{2,3}',language):
        raise ValueError("Language must be 'auto' (original video language) or a 2-3 letter ISO code.")
    audience=raw.get('made_for_kids','no')
    if audience not in ('yes','no'): raise ValueError('Select the intended audience')
    if yt.get('expected_channel_id') and yt['expected_channel_id']!=cid: raise ValueError('This profile already targets another channel; create a separate profile to avoid cross-channel queue reuse')
    if mode!='review' and (verified!=cid or raw.get('confirm_upload')!='yes'): raise ValueError('Verify the connected channel and explicitly confirm uploading first')
    if mode=='automatic_public' and raw.get('confirm_public')!='yes': raise ValueError('Explicit public publishing consent required')
    privacy='public' if mode=='automatic_public' else 'private'
    lo=bounded(raw,'min_duration',30,120,30); hi=bounded(raw,'max_duration',lo,120,45)
    for src_tpl in c.get('creator_source_templates',{}).values():
        if isinstance(src_tpl,dict) and src_tpl.get('max_duration') is not None and int(src_tpl['max_duration'])<lo:
            raise ValueError('Channel minimum duration exceeds a saved source maximum duration; update source durations first.')
    day=bounded(raw,'daily',1,24,3); interval=bounded(raw,'interval',1,168,4)
    category=raw.get('category','general')
    if category not in CATEGORIES: raise ValueError('Invalid default category')
    policy=c.setdefault('automation_policy',{}); policy.update(enabled=True,mode=mode,min_duration=lo,max_duration=hi,channel_name=name,category=category,language=language,hashtags=raw.get('hashtags','')[:400],description=raw.get('description','')[:1000])
    policy['public_channel_consent']=cid if mode=='automatic_public' else None
    if mode!='automatic_public' and 'lifecycle' in c: c['lifecycle'].update(schedule=False,schedule_channel=None)
    yt.update(expected_channel_id=cid,privacy_status=privacy,notify_subscribers=False,made_for_kids=audience=='yes')
    c.setdefault('transcription',{})['language']=language
    pub.update(enabled=True,auto_upload=mode!='review',auto_approve=False,max_uploads_per_day=day,upload_interval_hours=interval,privacy_status=privacy)
    c.setdefault('duplicates',{})['enabled']=True
    c.setdefault('pipeline',{})['version']='1.2.0-alpha'
    c.setdefault('orchestrator',{}).setdefault('services',{})['publishing_worker']=mode!='review'
    return c


def source_entry(raw,existing=None):
    sid=raw.get('source_id','').strip()
    if not SID.fullmatch(sid): raise ValueError('Source ID must use letters, numbers, hyphens or underscores')
    cid=channel_id(raw.get('source_channel','')); authorized=raw.get('reuse_authorized')=='yes'; enabled=raw.get('enabled')=='yes'
    if enabled and not authorized: raise ValueError('Enabled sources require confirmed reuse rights')
    s=dict(id=sid,name=raw.get('source_name','').strip()[:100],platform='youtube',enabled=enabled,channel_id=cid,channel_url='https://www.youtube.com/channel/'+cid,category=raw.get('source_category','general'),detector='v3',max_clips=bounded(raw,'max_clips',1,10,3),min_duration_seconds=bounded(raw,'source_min',30,14400,120),max_duration_seconds=bounded(raw,'source_max',30,86400,14400),check_interval_seconds=bounded(raw,'check_interval',60,86400,300),reuse_authorized=authorized,source_credit=raw.get('source_credit','').strip()[:100] or None)
    SourceConfig(**s).validate()
    settings=normalize(dict(category=s['category'],layout=raw.get('layout','auto'),max_clips=s['max_clips'],min_duration=bounded(raw,'clip_min',30,120,30),max_duration=bounded(raw,'clip_max',30,120,60),facecam=raw.get('facecam','0.02,0.02,0.28,0.28'),auto_facecam=raw.get('auto_facecam','no')))
    # Unattended sources may mix gameplay, IRL and sports footage.
    from pipeline.automation_policy import safe_automatic_layout
    safe_automatic_layout({'layout':{'mode':settings['layout']},'creator_job':settings})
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
    from pipeline.privacy_consent import require
    if action not in ('emergency_stop','cleanup_now','disable_source'):
        require(app.config)
    from pipeline.local_source_policy import local_only, require_remote
    if action in ('save_source','save_discovery','backfill'): require_remote(app.config)
    if action=='oauth': return connect(app)
    if action=='check_oauth': return start_verification(app,interactive=False)
    if action=='emergency_stop':
        if hasattr(app,'master_control'): app.master_control('stop')
        else: app.stop()
        # Disable new work and uploads even after a restart. External running services must be stopped separately.
    resolved_source=None
    if action=='save_source':
        resolved_source=resolve_source_reference(app,raw.get('source_channel',''))
    with app.control_lock,ExitStack() as stack:
        app._cleanup_exited()
        if app.child or app.original!=app.config_path.read_bytes(): raise ValueError('Stop automation and restart dashboard if configuration changed')
        stack.enter_context(ApplicationLock(app.orch.get('instance_lock','database/orchestrator.lock')))
        stack.enter_context(ApplicationLock(app.root/'data'/'creator_jobs'/'creator.lock'))
        stack.enter_context(ApplicationLock(app.pub.get('worker_lock','database/publishing_worker.lock')))
        ig_lock = app.config.get('instagram',{}).get('worker_lock')
        if ig_lock: stack.enter_context(ApplicationLock(ig_lock))
        if getattr(app,'oauth_running',False): raise ValueError('Wait for the local Google authorization window to finish')
        c=copy.deepcopy(app.config); path,sources=current_sources(app); changed_sources=False
        if action=='enable_private_sources':
            from pipeline.local_source_policy import enable_private_sources
            enable_private_sources(app.root,c,raw.get('confirm_private_sources')=='yes')
        elif action=='save_channel': c=build_config(c,raw,verified_destination(app))
        elif action=='save_lifecycle':
            from pipeline.lifecycle import settings, schedule_enabled
            schedule=raw.get('schedule')=='yes'; cleanup=raw.get('cleanup')=='yes'
            cid=c.get('youtube',{}).get('expected_channel_id')
            if schedule and (verified_destination(app)!=cid or not cid or raw.get('confirm_schedule')!='yes'):
                raise ValueError('Verify YouTube and confirm server-side public scheduling first.')
            if cleanup and raw.get('confirm_cleanup')!='yes': raise ValueError('Confirm verified media deletion.')
            c['lifecycle']=dict(schedule=schedule,cleanup=cleanup,protect=raw.get('protect')=='yes',
                publish_times=[x.strip() for x in raw.get('publish_times','10:00,14:00,18:00').split(',')],
                publish_timezone=raw.get('publish_timezone',c.get('lifecycle',{}).get('publish_timezone','Asia/Kolkata')),
                backlog_days=bounded(raw,'backlog_days',1,8,7),min_free_gb=bounded(raw,'min_free_gb',1,1000,20),
                max_media_gb=bounded(raw,'max_media_gb',1,1000,30),schedule_channel=cid if schedule else None,
                scheduled_uploads_per_day=bounded(raw,'scheduled_uploads_per_day',1,24,10),
                scheduled_upload_interval_minutes=bounded(raw,'scheduled_upload_interval_minutes',1,10080,5))
            settings(c)
            if schedule and not schedule_enabled(c): raise ValueError('Select automatic_public and save channel settings first.')
            c.setdefault('pipeline',{})['version']='1.2.0-alpha'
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
            if verified_destination(app)!=c.get('youtube',{}).get('expected_channel_id'): raise ValueError('Verify YouTube first.')
            from pipeline.youtube_uploader import YouTubeUploader
            from pipeline.upload_recovery import UploadRecoveryManager
            uploader=YouTubeUploader(c.get('youtube',{})); uploader.connect()
            try:
                cleaner=Cleanup(c,app.queue,UploadRecoveryManager(app.queue.database_path))
                count=cleaner.run(uploader.youtube)
            finally:
                if getattr(uploader,'youtube',None) is not None and hasattr(uploader.youtube,'close'):
                    uploader.youtube.close()
            from pipeline.media_retention import prune_terminal_attempts
            extra,freed=prune_terminal_attempts(cleaner)
            return f'Verified cleanup finished: {count} clip/archive files and {extra} obsolete source/attempt files removed. Protected and unresolved files retained.'
        elif action=='save_discovery':
            c.setdefault('source_monitor',{})['discover_livestreams']=raw.get('discover_livestreams')=='yes'
        elif action=='save_instagram':
            from pipeline.instagram_publisher import (
                default_ig_token_path, save_ig_credentials, read_ig_credentials,
                exchange_long_lived_token, sanitize_graph_error
            )
            ig_uid=raw.get('ig_user_id','').strip()
            if not re.fullmatch(r'\d{5,30}',ig_uid):
                raise ValueError('Instagram User ID must be a numeric Meta Graph IG User ID (5–30 digits).')
            ig_enabled=raw.get('ig_enabled')=='yes'
            ig_auto=raw.get('ig_auto_upload')=='yes'
            ig_paused=raw.get('ig_pause_uploads')=='yes'
            ig_share=raw.get('ig_share_to_feed')=='yes'
            ig_daily=bounded(raw,'ig_daily',1,25,3)
            ig_interval=bounded(raw,'ig_interval',1,168,4)
            if ig_auto and raw.get('confirm_ig_auto')!='yes':
                raise ValueError('Confirm automated Instagram Reels publishing authorization first.')
            ig_cfg=c.setdefault('instagram',{})
            prof=c.get('publishing',{}).get('channel_id','default')
            default_tok=('credentials/ig_token.json' if prof=='default' else f'credentials/profiles/{prof}/ig_token.json')
            default_wlock=('database/instagram_worker.lock' if prof=='default' else f'data/profiles/{prof}/database/instagram_worker.lock')
            ig_cfg.setdefault('token_path',default_tok)
            ig_cfg.setdefault('worker_lock',default_wlock)
            ig_cfg.update(
                ig_user_id=ig_uid,
                enabled=ig_enabled,
                auto_upload=ig_auto,
                pause_uploads=ig_paused,
                share_to_feed=ig_share,
                max_uploads_per_day=ig_daily,
                upload_interval_hours=ig_interval,
                api_version=str(ig_cfg.get('api_version') or 'v22.0'),
            )
            ig_cfg.pop('access_token',None)
            tok_input=raw.get('ig_access_token','').strip()
            app_id=raw.get('ig_app_id','').strip()
            app_secret=raw.get('ig_app_secret','').strip()
            if tok_input:
                if app_id or app_secret:
                    if not (app_id and app_secret):
                        raise ValueError('Provide both Meta App ID and App Secret for 60-day token exchange, or leave both blank.')
                    tok_input=exchange_long_lived_token(app_id,app_secret,tok_input,api_version=ig_cfg['api_version'])['access_token']
                tok_file=default_ig_token_path(c,root=app.root)
                save_ig_credentials(tok_file,ig_uid,tok_input,username=ig_cfg.get('account_name',''),api_version=ig_cfg['api_version'])
            elif ig_enabled:
                existing_creds=read_ig_credentials(c,root=app.root)
                if not existing_creds.get('access_token'):
                    raise ValueError('Paste a Meta Instagram access token to enable Instagram auto-upload.')
                if existing_creds.get('has_token_file') and existing_creds.get('ig_user_id')!=ig_uid:
                    save_ig_credentials(default_ig_token_path(c,root=app.root),ig_uid,existing_creds['access_token'],api_version=ig_cfg['api_version'])
            c.setdefault('orchestrator',{}).setdefault('services',{})['instagram_worker']=bool(ig_enabled and ig_auto and not ig_paused)
        elif action=='verify_instagram':
            from pipeline.instagram_publisher import verify_ig_connection
            res=verify_ig_connection(c,root=app.root)
            if res.get('username'):
                c.setdefault('instagram',{})['account_name']=res['username']
        elif action=='disconnect_instagram':
            from pipeline.instagram_publisher import default_ig_token_path
            from pipeline.token_store import acquire_token_lock
            tok_file=default_ig_token_path(c,root=app.root)
            if tok_file.exists():
                with acquire_token_lock(tok_file):
                    tok_file.unlink(missing_ok=True)
            c.setdefault('instagram',{}).update(enabled=False,auto_upload=False,account_name='')
            c.setdefault('orchestrator',{}).setdefault('services',{})['instagram_worker']=False
        elif action=='save_music':
            from pipeline.creator_jobs import CreatorJobs,scoped,AUDIO
            j=CreatorJobs(app.root,app.config_path)
            gain=float(raw.get('default_music_volume','0.06'))
            if not 0<=gain<=.3: raise ValueError('Music volume must be 0–30%')
            name=raw.get('default_music','')
            opts=c.setdefault('editing_v12',{})
            opts['default_music']='__auto__' if name=='__auto__' else str(scoped(j.assets/'music',name,AUDIO)) if name else ''
            opts['default_music_volume']=gain
        elif action=='save_source':
            resolved,title=resolved_source
            raw=dict(raw,source_channel=resolved)
            if not raw.get('source_id','').strip(): raw['source_id']='yt_'+resolved
            if not raw.get('source_name','').strip(): raw['source_name']=title or resolved
            s,t=source_entry(raw)
            edit=raw.get('editing_source','')
            if edit and edit!=s['id']: raise ValueError('Source ID cannot be changed while editing; add a new source instead')
            if any(x['id']!=s['id'] and x.get('channel_id')==s['channel_id'] for x in sources['sources']): raise ValueError('This channel is already registered under another source ID')
            from pipeline.creator_jobs import CreatorJobs,scoped,AUDIO,MEDIA
            j=CreatorJobs(app.root,app.config_path)
            for key,folder,ext in [('music','music',AUDIO),('brand','brands',{'.json'}),('outro','outros',MEDIA)]:
                if raw.get(key) and not (key=='music' and raw[key]=='__off__'): t[key]=str(scoped(j.assets/folder,raw[key],ext))
            if raw.get('music')=='__off__': t['music_disabled']=True
            if raw.get('music_volume'):
                gain=float(raw['music_volume'])
                if not 0<=gain<=.3: raise ValueError('Music volume must be 0–30%')
                t['music_volume']=gain
            limits(c)
            if t['max_duration']<max(t['min_duration'],limits(c)[0]): raise ValueError('Source maximum is less than channel minimum')
            old=[x for x in sources['sources'] if x['id']==s['id']]
            if old and 'editing_source' in raw and not edit: raise ValueError('This source ID already exists. Use Edit on its saved row.')
            # Rebinding an existing source ID could invalidate historical source authorization.
            if old and (old[0].get('channel_id')!=s['channel_id']): raise ValueError('Use a new source ID for a different source channel')
            sources['sources']=[s if x['id']==s['id'] else x for x in sources['sources']] if old else sources['sources']+[s]
            # Retain explicit framing preference, not the normalized auto fallback.
            requested=raw.get('layout','auto')
            if requested not in ('auto','blurred_background','smart_crop','center_crop','original','gaming_split'):
                raise ValueError('Invalid source layout.')
            t['requested_layout']=requested
            opts=c.setdefault('editing_v12',{})
            if 'facecam_present' in raw:  # old clients must not clear an existing setting
                regions=opts.setdefault('verified_facecams',{})
                if raw.get('verified_facecam')=='yes':
                    if s['category']!='gaming': raise ValueError('Verified webcam requires a gaming source.')
                    from pipeline.creative_editor import region
                    box=region(raw.get('facecam',''))
                    if box[2]>.5 or box[3]>.6: raise ValueError('Use a small webcam region, not a gameplay region.')
                    regions[s['id']]=list(box)
                else: regions.pop(s['id'],None)
                opts['allow_verified_facecam']=bool(regions)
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
            if not cid or verified_destination(app)!=cid: raise ValueError('Verify destination channel first')
            if not local_only(c) and not any(s.get('enabled') and s.get('reuse_authorized') for s in sources['sources']): raise ValueError('Add an enabled authorized source first')
            if c.get('automation_policy',{}).get('enabled') is not True: raise ValueError('Save channel settings first')
            c.setdefault('source_monitor',{})['enabled']=True
            c.setdefault('processing',{}).update(enabled=True,auto_enqueue=True,auto_process=True)
            c.setdefault('orchestrator',{})['enabled']=True
            c['orchestrator'].setdefault('services',{}).update(source_monitor=True,processing_scheduler=True,processing_worker=True,publishing_handoff=True,publishing_worker=c['publishing'].get('auto_upload') is True)
            if local_only(c):
                c['source_monitor']['enabled']=False
                c['processing'].update(enabled=False,auto_enqueue=False,auto_process=False)
                c['orchestrator']['services'].update(source_monitor=False,processing_scheduler=False,processing_worker=False,publishing_handoff=False)
        elif action=='emergency_stop':
            c.setdefault('source_monitor',{})['enabled']=False
            c.setdefault('processing',{}).update(enabled=False,auto_enqueue=False,auto_process=False)
            c.setdefault('publishing',{}).update(auto_upload=False,auto_approve=False)
            c.setdefault('instagram',{}).update(auto_upload=False,pause_uploads=True)
            c.setdefault('orchestrator',{})['enabled']=False
            c['orchestrator'].setdefault('services',{})['instagram_worker']=False
            c.setdefault('automation_policy',{}).update(mode='review',public_channel_consent=None)
            c.setdefault('lifecycle',{}).update(schedule=False,schedule_channel=None)
            c.setdefault('youtube',{})['privacy_status']='private'
            c['publishing']['privacy_status']='private'
        else: raise ValueError('Unknown automation action')
        previous=path.read_bytes() if path.exists() else None
        backups_root=app.root/'logs'/'automation_config_backups'
        backup=backups_root/uuid.uuid4().hex
        backup.mkdir(parents=True,exist_ok=False)
        (backup/'config.yaml').write_bytes(app.original)
        if previous is not None: (backup/'sources.yaml').write_bytes(previous)
        if backups_root.is_dir():
            import shutil
            existing_backups=sorted((p for p in backups_root.iterdir() if p.is_dir()),key=lambda p:p.stat().st_mtime,reverse=True)
            for stale_backup in existing_backups[25:]:
                shutil.rmtree(stale_backup,ignore_errors=True)
        if changed_sources: write_yaml(path,sources)
        try: write_yaml(app.config_path,c)
        except BaseException:
            if changed_sources:
                if previous is None: path.unlink(missing_ok=True)
                else: path.write_bytes(previous)
            raise
        refresh(app,c)
        if action=='enable_private_sources': return 'Authorized YouTube-source controls restored. Add sources below. Workflow remains stopped and uploads paused; existing settings and records retained.'
        return 'Saved. '+('Use Start configured orchestrator on the dashboard to launch.' if action=='enable_workflow' else 'Automation settings updated; no uploads were initiated by this action.')


def connect(app):
    return start_verification(app,interactive=True)


def handle(app,handler):
    if handler.headers.get('Content-Type','').split(';')[0]!='application/x-www-form-urlencoded': raise ValueError('Expected form')
    n=int(handler.headers.get('Content-Length','0'))
    if not 0<n<=16384: raise ValueError('Invalid form size')
    raw={k:v[-1] for k,v in parse_qs(handler.rfile.read(n).decode('utf-8'),max_num_fields=40,keep_blank_values=True).items()}
    if not hmac.compare_digest(raw.get('token',''),app.token): raise ValueError('Invalid confirmation token')
    action=raw.get('action','')
    from urllib.parse import urlencode
    anchors={'save_channel':'destination','oauth':'destination','check_oauth':'destination','save_instagram':'instagram','verify_instagram':'instagram','disconnect_instagram':'instagram','enable_private_sources':'sources','save_source':'sources','disable_source':'sources','save_music':'music','save_discovery':'sources','enable_workflow':'workflow','emergency_stop':'workflow','save_lifecycle':'storage','cleanup_now':'storage','backfill':'backfill'}
    handler.setup_redirect='/automation-setup#'+anchors.get(action,'destination')
    if action=='save_source' and SID.fullmatch(raw.get('source_id','')):
        handler.setup_redirect='/automation-setup?'+urlencode({'edit':raw['source_id']})+'#sources'
    try:
        result=apply(app,raw)
    except (ValueError,RuntimeError,OSError):
        if action=='save_source':
            app.source_draft={k:v for k,v in raw.items() if k not in ('token','action')}
            handler.setup_redirect='/automation-setup?draft=1#sources'
        raise
    if action=='save_source': app.source_draft=None
    return result


def page(app,query=None):
    p=app.config.get('automation_policy',{}); yt=app.config.get('youtube',{}); pub=app.pub; _,data=current_sources(app)
    from pipeline.creator_jobs import CreatorJobs,AUDIO,MEDIA
    assets=CreatorJobs(app.root,app.config_path)
    token=f'<input type="hidden" name="token" value="{e(app.token)}">'; disabled='' if app.allow_control else ' disabled'
    def form(action,body): return f'<form method="post" action="/automation-setup">{token}<input type="hidden" name="action" value="{action}">{body}</form>'
    def inp(name,label,value='',kind='text',attrs=''): return f'<label>{e(label)}<input name="{name}" type="{kind}" value="{e(value)}" {attrs}></label>'
    def button(text): return f'<button{disabled}>{e(text)}</button>'
    def select(name,label,values,current): return f'<label>{e(label)}<select name="{name}">{options(values,current)}</select></label>'
    def asset(name,label,folder,ext,current='',extra=()):
        if current:
            path=Path(current)
            if path.is_absolute():
                try: current=path.resolve().relative_to((assets.assets/folder).resolve()).as_posix()
                except ValueError: current=path.name
            else: current=path.as_posix()
        choices=assets.choices(assets.assets/folder,ext)
        if current and current not in choices and current not in [x[0] for x in extra]: choices=choices+[current]
        extras=''.join(f'<option value="{e(v)}"'+(' selected' if v==current else '')+f'>{e(t)}</option>' for v,t in extra)
        return f'<label>{e(label)}<select name="{name}"><option value="">'+('Use channel default' if name=='music' else 'None')+'</option>'+extras+options(choices,current)+'</select></label>'
    query=query or {}; edit=query.get('edit',[''])[0]
    old=next((x for x in data['sources'] if x['id']==edit),{})
    tmpl=app.config.get('creator_source_templates',{}).get(edit,{})
    draft=dict(source_id=old.get('id',''),source_name=old.get('name',''),source_channel=old.get('channel_id') or old.get('channel_url',''),source_category=old.get('category',p.get('category','general')),layout=tmpl.get('requested_layout',tmpl.get('layout','auto')),max_clips=old.get('max_clips',3),clip_min=tmpl.get('min_duration',30),clip_max=tmpl.get('max_duration',60),source_min=old.get('min_duration_seconds',120),source_max=old.get('max_duration_seconds',14400),check_interval=old.get('check_interval_seconds',300),music='__off__' if tmpl.get('music_disabled') else tmpl.get('music',''),music_volume=tmpl.get('music_volume',.06),brand=tmpl.get('brand',''),outro=tmpl.get('outro',''),source_credit=old.get('source_credit') or '',reuse_authorized='yes' if old.get('reuse_authorized') else '',enabled='yes' if old.get('enabled') else '',editing_source=edit if old else '')
    facecam=app.config.get('editing_v12',{}).get('verified_facecams',{}).get(edit)
    draft.update(verified_facecam='yes' if facecam else '',facecam=','.join(map(str,facecam)) if facecam else '0.02,0.02,0.28,0.28')
    if query.get('draft')==['1'] and getattr(app,'source_draft',None): draft.update(app.source_draft)
    def val(k): return draft[k]
    def tick(k): return ' checked' if val(k)=='yes' else ''
    opts=app.config.get('editing_v12',{})
    music_form=form('save_music',asset('default_music','Default licensed track','music',AUDIO,opts.get('default_music',''),(('__auto__','Automatic · original instrumental rotation'),))+inp('default_music_volume','Music gain (0–0.30)',opts.get('default_music_volume',.06),'number','min="0" max=".3" step=".01"')+button('Save channel music'))
    discovery_form=form('save_discovery',f'<label><input type="checkbox" name="discover_livestreams" value="yes" {"checked" if app.source.get("discover_livestreams") else ""}> Monitor completed livestream archives across this profile (active streams remain excluded)</label>'+button('Save discovery settings'))
    from pipeline.music_library import previews
    from urllib.parse import urlencode
    tracks=previews(app.root,assets.assets/'music')
    library='<div class="cf-music-grid">'+''.join(f'<article><strong>{e(row["title"])}</strong><small>{e(row["mood"])} · {e(row["bpm"])} BPM · original instrumental</small><audio controls preload="none" src="/studio-editor-music?{e(urlencode({"name":row["file"]}))}"></audio></article>' for row in tracks)+'</div>' if tracks else '<p>No built-in audio found.</p>'
    music_section='<section id="music"><h2>Background music</h2><p>Optional channel-wide track. Upload music you have rights to in <a href="/studio#assets">Creator Studio → Music library</a>. Choose a quiet gain (0.06 = 6% amplitude); speech automatically ducks the music. Source overrides take priority. No track means original audio only. Automatic rotation selects only the bundled original instrumentals. Speech ducking and fades are built in.</p>'+music_form+'<h3>Built-in audio previews</h3>'+library+'</section>'
    lang_cur=p.get('language','auto') if (p.get('language','auto') in LANGUAGES or re.fullmatch(r'[a-z]{2,3}',str(p.get('language','')))) else 'auto'
    lang_field='<label>Transcription language<select name="language"><option value="auto"'+(' selected' if lang_cur=='auto' else '')+'>Auto-detect original language (auto)</option><option value="en"'+(' selected' if lang_cur=='en' else '')+'>English (en)</option><option value="hi"'+(' selected' if lang_cur=='hi' else '')+'>Hindi (hi)</option></select></label>'
    channel=form('save_channel',inp('channel_name','Channel name',p.get('channel_name',''))+inp('channel_id','YouTube channel ID',yt.get('expected_channel_id',''))+select('category','Default niche',CATEGORIES,p.get('category','general'))+lang_field+select('made_for_kids','Made for kids?',('no','yes'),'yes' if yt.get('made_for_kids') is True else 'no')+inp('hashtags','Default hashtags',p.get('hashtags',''))+inp('description','Description suffix',p.get('description',''))+select('mode','Mode',MODES,p.get('mode','review'))+inp('min_duration','Minimum content duration (seconds)',p.get('min_duration',30),'number','min="30" max="120" required')+inp('max_duration','Maximum content duration (seconds)',p.get('max_duration',45),'number','min="30" max="120" required')+inp('daily','Daily upload limit',pub.get('max_uploads_per_day',3),'number','min="1" max="24" required')+inp('interval','Minimum hours between uploads',pub.get('upload_interval_hours',4),'number','min="1" max="168" required')+'<label><input type="checkbox" name="confirm_upload" value="yes"> I explicitly authorize automated uploads to the verified channel.</label><label><input type="checkbox" name="confirm_public" value="yes"> I authorize PUBLIC publishing without per-video approval, including existing eligible approved queue items.</label>'+button('Save channel settings'))
    source=form('save_source',f'<input type="hidden" name="editing_source" value="{e(val("editing_source"))}">'+inp('source_id','Local source ID (optional; generated from channel ID)',val('source_id'),attrs='pattern="[A-Za-z0-9_-]+" maxlength="48"'+(' readonly' if val('editing_source') else ''))+inp('source_name','Source display name (optional)',val('source_name'))+inp('source_channel','YouTube source channel link / @handle / UC ID',val('source_channel'),attrs='required placeholder="https://www.youtube.com/@channel"')+select('source_category','Source category',CATEGORIES,val('source_category'))+select('layout','Editing layout',('auto','blurred_background','smart_crop','center_crop','original','gaming_split'),val('layout'))+'<small>Intelligent editing preserves full-frame footage when content is ambiguous. Gaming split requires a verified webcam region and stable detected face.</small><input type="hidden" name="facecam_present" value="yes">'+inp('facecam','Gaming webcam x,y,w,h (normalized fractions)',val('facecam'))+f'<label><input type="checkbox" name="verified_facecam" value="yes"{tick("verified_facecam")}> I checked the webcam region on this source. Use facecam above gameplay only if stable gameplay and webcam are detected.</label>'+inp('max_clips','Maximum clips per video',val('max_clips'),'number','min="1" max="10"')+inp('clip_min','Minimum clip seconds',val('clip_min'),'number','min="30" max="120"')+inp('clip_max','Maximum clip seconds',val('clip_max'),'number','min="30" max="120"')+inp('source_min','Minimum source video length (seconds)',val('source_min'),'number','min="30" max="14400"')+inp('source_max','Maximum source video length (seconds)',val('source_max'),'number','min="30" max="86400"')+inp('check_interval','Monitoring interval seconds',val('check_interval'),'number','min="60" max="86400"')+asset('music','Licensed background music','music',AUDIO,val('music'),(('__off__','No music for this source'),))+inp('music_volume','Music gain (0–0.30)',val('music_volume'),'number','min="0" max=".3" step=".01"')+asset('brand','Channel brand kit','brands',{'.json'},val('brand'))+asset('outro','Custom licensed outro','outros',MEDIA,val('outro'))+inp('source_credit','Source credit',val('source_credit'))+f'<label><input type="checkbox" name="reuse_authorized" value="yes"{tick("reuse_authorized")}> I have the content rights and applicable YouTube/platform permission to acquire, edit and republish these videos.</label><label><input type="checkbox" name="enabled" value="yes"{tick("enabled")}> Enable source</label>'+button('Save / update source'))
    from urllib.parse import quote
    rows=''.join('<tr><td>'+e(s['id'])+'</td><td>'+e(s['name'])+'</td><td>'+e(s.get('channel_id'))+'</td><td>'+e(s.get('category'))+'</td><td>'+('Enabled' if s.get('enabled') else 'Disabled')+' / '+('Authorized' if s.get('reuse_authorized') else 'Not authorized')+'</td><td><a class="cf-button" href="/automation-setup?edit='+quote(s['id'],safe='')+'#sources">Edit</a> '+form('disable_source',f'<input type="hidden" name="source_id" value="{e(s["id"])}">'+button('Disable / revoke'))+'</td></tr>' for s in data['sources'])
    choices=''.join(f'<option value="{e(s["id"])}">{e(s["name"])} ({e(s["id"])})</option>' for s in data['sources'] if s.get('enabled') and s.get('reuse_authorized'))
    backfill_section='<section id="backfill"><h2>5 · Historical content backfill</h2><p>Stop all workers first. Release previously baselined videos from an authorized source after fresh eligibility checks. New videos retain higher processing priority. Existing jobs, skipped and processed videos are not reset. This can lead to public scheduled uploads under the current automation settings.</p>'+form('backfill','<label>Authorized source<select name="source_id" required>'+choices+'</select></label>'+select('backfill_window','History window',('latest','7_days'),'latest')+inp('backfill_limit','Maximum historical videos',5,'number','min="1" max="10" required')+'<label><input type="checkbox" name="confirm_backfill" value="yes" required> I authorize processing these existing videos and publishing under my saved settings.</label>'+button('Queue historical videos'))+'<small>Only already registered baseline videos returned by current discovery are eligible. Start automation afterward. Repeating this action may select additional remaining baseline videos.</small></section>'
    from pipeline.lifecycle import settings,storage_stats,schedule_zone,utc,backlog_status,scheduled_upload_limits
    from pipeline.upload_recovery import UploadRecoveryManager
    lc=settings(app.config); stats=storage_stats(app.config)
    def check(name,label,checked=False): return f'<label><input type="checkbox" name="{name}" value="yes" {"checked" if checked else ""}> {e(label)}</label>'
    lifecycle=form('save_lifecycle',check('protect','Pause automatic processing at storage limits',lc['protect'])+inp('min_free_gb','Minimum free disk (GiB)',lc['min_free_gb'],'number','min="1" max="1000"')+inp('max_media_gb','Media budget (GiB)',lc['max_media_gb'],'number','min="1" max="1000"')+check('cleanup','Remove verified uploaded automatic media',lc['cleanup'])+check('confirm_cleanup','I authorize irreversible deletion of verified automatic media and safe abandoned attempt files')+check('schedule','Schedule future public releases on YouTube',lc['schedule'])+inp('publish_times','Publishing times (comma-separated local HH:MM)',','.join(lc['publish_times']))+inp('publish_timezone','Publishing timezone (IANA, e.g. Asia/Kolkata or UTC)',app.config.get('lifecycle',{}).get('publish_timezone','Asia/Kolkata'))+ '<small>Changes affect new reservations only; previously scheduled releases keep their original UTC time. DST gaps are skipped and repeated times occur once.</small>'+inp('backlog_days','Scheduling window (days)',lc['backlog_days'],'number','min="1" max="8"')+inp('scheduled_uploads_per_day','Scheduled-mode upload limit (rolling 24 hours)',app.config.get('lifecycle',{}).get('scheduled_uploads_per_day',10),'number','min="1" max="24" required')+inp('scheduled_upload_interval_minutes','Scheduled-mode minutes between uploads',app.config.get('lifecycle',{}).get('scheduled_upload_interval_minutes',5),'number','min="1" max="10080" required')+check('confirm_schedule','I authorize YouTube to publish scheduled videos while my computer is off')+button('Save storage & schedule'))
    recovery=UploadRecoveryManager(app.queue.database_path)
    coverage=backlog_status(app.config,recovery.get_states(),yt.get("expected_channel_id"))
    rates=scheduled_upload_limits(app.config)
    slots=[]
    for row in recovery.get_states():
        if row.get('publish_at') and row.get('destination_channel_id')==yt.get('expected_channel_id'):
            slots.append((utc(row['publish_at']),row))
    schedule_rows=''.join(f'<tr><td>{e(r["queue_id"])}</td><td>{e(dt.astimezone(schedule_zone(app.config)).strftime("%d %b %Y %H:%M %Z"))}</td><td>{e(r["state"])} / {e("confirmed" if r.get("schedule_confirmed") else "unconfirmed")}</td><td>{e(r.get("youtube_video_id") or "—")}</td></tr>' for dt,r in sorted(slots,key=lambda x:x[0])[-100:])
    storage_section=f'<section id="storage"><h2>4 · Storage &amp; scheduled publication</h2><p>Tracked media: {e(stats["media_gb"])} GiB · minimum available across media drives: {e(stats["free_gb"])} GiB.</p><p>Cleanup removes verified uploaded automatic workspace clips and matching archives after YouTube confirms processing. It also removes settled source/audio media and old abandoned, unreferenced attempts; active jobs, valid retry checkpoints, review clips, manual assets and unresolved uploads are retained. Limits pause new processing and check active processing periodically; they are not filesystem quotas.</p>{lifecycle}{form("cleanup_now",check("confirm_cleanup","Run verified cleanup now")+button("Clean up now (workers stopped)"))}<p>Scheduling uses private uploads with a future YouTube publication time. Effective scheduled-mode transport limit: {e(rates[0])} uploads per rolling 24 hours, {e(rates[1])} minutes apart. Save the new fields explicitly to change the old limits. Local backlog: {e(coverage["confirmed"])} confirmed / {e(coverage["target"])} eligible slots; {e(coverage["open"])} open, {e(coverage["unconfirmed"])} reserved but unconfirmed. Expired unresolved reservations: {e(coverage["missed_unconfirmed"])}. These require reconciliation, not blind reupload. Stopping ClipForge does NOT cancel already scheduled YouTube publications; manage them in YouTube Studio.</p><table><tr><th>Queue ID</th><th>Reserved time</th><th>Local upload state</th><th>YouTube ID</th></tr>{schedule_rows}</table><small>Reservations are not proof of public visibility. Verify upcoming releases in YouTube Studio.</small></section>'
    from pipeline.local_source_policy import local_only, MESSAGE
    source_section=('<section id="sources"><h2>2 · Local source files</h2><p>'+e(MESSAGE)+'</p><p><a href="/studio">Open Creator Studio to import a video</a></p></section>') if local_only(app.config) else f'''<section id="sources"><h2>2 · Authorized sources ({len(data["sources"])})</h2><p>Add multiple authorized sources with unique IDs. Existing sources stay saved. Stop this profile before editing.</p><p><a class="cf-button" href="/automation-setup#sources">+ Add another source</a></p><table><tr><th>ID</th><th>Name</th><th>Channel</th><th>Niche</th><th>Enabled / authorized</th><th>Action</th></tr>{rows}</table>{discovery_form}<h3>{"Edit saved source" if val("editing_source") else "Add source"}</h3>{source}</section>'''
    if local_only(app.config):
        from pipeline.release_guard import restricted
        backfill_section=''
        if not restricted() and not restricted(app.root) and app.config.get('source_acquisition')=='local_only':
            source_section='<section id="sources"><h2>2 · Sources</h2><p>This profile was enrolled in local-file-only mode. That mode disables channel monitoring, URL input and backfill. The original authorized YouTube-source workflow is available in this private development installation.</p>'+form('enable_private_sources','<label><input type="checkbox" name="confirm_private_sources" value="yes" required> I have rights and applicable platform permission for automated acquisition and reuse; I understand this development mode is not a public-release approval.</label>'+button('Enable authorized YouTube sources'))+'<small>Stop the profile and acknowledge the privacy notice first. This restores source controls with the workflow stopped and uploads paused. Existing destination, publishing mode, rates, schedules, files, queues and tokens stay intact. Add sources, enable the workflow and resume explicitly.</small><p><a href="/studio">Import local video in Creator Studio</a></p></section>'
    else:
        source_section=source_section.replace('Add multiple authorized sources with unique IDs.','Paste a YouTube channel link or @handle; channel ID and name can be generated automatically. Add multiple authorized sources with unique IDs.')
    return f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Automation setup</title><style>:root{{color-scheme:dark}}body{{font:15px system-ui;background:#0a101c;color:#e7edf8;max-width:1100px;margin:auto;padding:24px}}section{{background:#142035;border:1px solid #30445e;padding:20px;border-radius:12px;margin:16px 0}}label{{display:block;margin:10px 0}}input,select,button{{font:inherit;padding:8px;border:1px solid #536987;border-radius:6px;background:#0e192a;color:#fff}}input:not([type=checkbox]),select{{display:block;width:min(95%,540px)}}button{{background:#245e70;cursor:pointer}}section>form{{max-width:100%}}#destination>form:first-of-type,#instagram>form:first-of-type,#sources>form:last-of-type,#storage>form:first-of-type,#music>form{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:6px 22px;align-items:end}}#destination>form:first-of-type>button,#instagram>form:first-of-type>button,#sources>form:last-of-type>button,#storage>form:first-of-type>button,#music>form>button{{justify-self:start}}#sources>form:last-of-type>small{{grid-column:1/-1}}input:not([type=checkbox]),select{{width:100%;max-width:100%}}#sources table{{margin:16px 0}}#sources form{{display:inline-block}}#sources>form{{display:block}}#sources td form{{margin:3px}}a{{color:#8dc8ff}}td{{padding:8px}}table{{width:100%}}small{{color:#a7b9cf}}</style><body><h1>Automation &amp; channel management</h1><nav><a href="/">Dashboard</a> · <a href="/studio">Creator Studio</a> · <a href="/automation-setup">Refresh</a></nav><p class="cf-notice" role="status">{e(getattr(app,'setup_message',''))}</p><section id="destination"><h2>1 · Publishing destination</h2><p>Active profile: {e(app.channel)}. The channel ID is locked once saved to protect existing queue ownership. Public mode publishes eligible clips directly to YouTube; check your existing approved queue first.</p>{channel}<p>OAuth: {e(connection_status(app)['message'])}</p>{form('check_oauth',button('Check saved connection'))}{form('oauth',button('Connect / verify YouTube account'))}<small>New channels reuse the valid desktop OAuth client from <code>credentials/client_secrets.json</code> in this installation when you click Connect, if their own client file is missing. Each channel must authorize separately; tokens are never copied. For a first-time installation, save the Desktop app JSON there or at <code>{e(yt.get("client_secrets","credentials/client_secrets.json"))}</code>. The local consent flow opens in your browser. No secrets are shown here.</small></section>{_instagram_section(app,form,inp,button,e)}{source_section}{music_section}<section id="workflow"><h2>3 · Activate automation</h2><p>Review: generate and queue only. Approved private: upload approved clips privately. Automatic private: newly handed-off authorized clips are auto-approved; duplicates still require review. Automatic public: eligible clips are uploaded publicly without per-clip approval; duplicate review and authorization gates remain active.</p>{form('enable_workflow','<label><input type="checkbox" name="confirm_start" value="yes"> Enable configured monitoring and processing.</label>'+button('Enable workflow'))}<p>After enabling, use the main dashboard Start button. Initial monitoring establishes a baseline; only new eligible videos are processed automatically. Use Historical content backfill to queue eligible existing videos.</p>{form('emergency_stop',button('Emergency stop &amp; disable automation'))}<small>Stops the dashboard-owned process and disables future work. Stop independently launched Task Scheduler instances separately.</small></section>{storage_section}{backfill_section}</body></html>'''


def _instagram_section(app,form,inp,button,e):
    from pipeline.instagram_publisher import ig_connection_summary, InstagramLedger
    ig=app.config.get('instagram',{})
    info=ig_connection_summary(app.config,root=app.root)
    try: ledger_summary=InstagramLedger(app.queue.database_path).summary(app.channel)
    except Exception: ledger_summary={'counts':{},'recent':[]}
    counts_txt=' · '.join(f"{k.replace('_',' ')}: {v}" for k,v in ledger_summary.get('counts',{}).items()) or 'No IG uploads recorded yet'
    ig_form=form('save_instagram',
        inp('ig_user_id','Instagram Business/Creator User ID (numeric)',ig.get('ig_user_id',''),attrs='placeholder="17841400000000000" required')
        +inp('ig_access_token','Meta Graph Access Token (leave blank to keep saved token)','','password','autocomplete="off" placeholder="EAAG..."')
        +inp('ig_app_id','Optional Meta App ID (for 60-day token exchange)','','text','autocomplete="off"')
        +inp('ig_app_secret','Optional Meta App Secret (never saved to disk)','','password','autocomplete="off"')
        +inp('ig_daily','Instagram daily Reels limit (1–25)',ig.get('max_uploads_per_day',3),'number','min="1" max="25" required')
        +inp('ig_interval','Minimum hours between IG Reels',ig.get('upload_interval_hours',4),'number','min="1" max="168" required')
        +f'<label><input type="checkbox" name="ig_share_to_feed" value="yes" {"checked" if ig.get("share_to_feed",True) is not False else ""}> Share Reels to Instagram profile grid</label>'
        +f'<label><input type="checkbox" name="ig_enabled" value="yes" {"checked" if ig.get("enabled") is True else ""}> Enable Instagram Reels target for this profile</label>'
        +f'<label><input type="checkbox" name="ig_auto_upload" value="yes" {"checked" if ig.get("auto_upload") is True else ""}> Enable independent Instagram auto-upload worker</label>'
        +f'<label><input type="checkbox" name="ig_pause_uploads" value="yes" {"checked" if ig.get("pause_uploads") is True else ""}> Pause Instagram uploads temporarily</label>'
        +'<label><input type="checkbox" name="confirm_ig_auto" value="yes"> I authorize automated Reels uploads to this Instagram Professional account via official Meta Graph API.</label>'
        +button('Save Instagram settings'))
    recent_rows=''.join(
        f"<tr><td>{e(r.get('clip_id'))}</td><td>{e(r.get('status'))}</td><td>{e(r.get('ig_media_id') or '—')}</td><td>{e(r.get('last_error') or '—')}</td></tr>"
        for r in ledger_summary.get('recent',[])[:8]
    )
    recent_tbl=(f'<table><tr><th>Clip</th><th>Status</th><th>IG Media ID</th><th>Note</th></tr>{recent_rows}</table>' if recent_rows else '')
    return (
        f'<section id="instagram"><h2>1b · Instagram Reels auto-upload (Official Meta Graph API)</h2>'
        f'<p>Status: <strong>{e(info["message"])}</strong> · Queue stats: {e(counts_txt)}</p>'
        f'<small>Runs on its own daily Reels schedule independently of YouTube limits. Uses Meta direct local upload (<code>rupload.facebook.com</code>) — no paid server needed. Requires an Instagram Professional account linked to a Facebook Page + a free Meta Developer App in Development Mode. Tokens are encrypted at rest and never exposed in HTML.</small>'
        +ig_form
        +form('verify_instagram',button('Verify Instagram connection'))
        +form('disconnect_instagram',button('Remove saved Instagram token'))
        +recent_tbl
        +'</section>'
    )
