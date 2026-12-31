"""Isolated channel profiles. The existing default configuration is not changed."""
import copy
import re
from pathlib import Path
import yaml

NAME = re.compile(r'[a-z][a-z0-9_-]{0,31}\Z')
CHANNEL = re.compile(r'UC[A-Za-z0-9_-]{22}\Z')


RESERVED = {'default','con','prn','aux','nul', *('com'+str(n) for n in range(1,10)), *('lpt'+str(n) for n in range(1,10))}


def normalize_name(raw):
    if not isinstance(raw,str) or not raw.strip().isascii():
        raise ValueError('Use a profile name of 1–32 ASCII letters, digits, underscores or hyphens; start with a letter.')
    name=re.sub(r' +','-',raw.strip()).lower()
    if not NAME.fullmatch(name):
        raise ValueError('Invalid profile name: start with a letter; use 1–32 letters, digits, underscores or hyphens. Spaces become hyphens.')
    if name in RESERVED:
        raise ValueError(f'Profile name "{name}" is reserved. Choose another name; the original default profile can only be restored.')
    return name


def check_slot(root,name,channel=None):
    """Read-only preflight. Never delete orphan data or reuse old credentials."""
    from pipeline.workspace_auth import no_links
    from pipeline.channel_lifecycle import configurations, read_config
    root=no_links(root); name=normalize_name(name)
    if channel is not None and (not isinstance(channel,str) or not CHANNEL.fullmatch(channel)):
        raise ValueError('Expected a YouTube UC channel ID')
    configs=configurations(root)
    for other,p in configs.items():
        same_name=other.casefold()==name
        same_channel=channel is not None and read_config(p).get('youtube',{}).get('expected_channel_id')==channel
        if not (same_name or same_channel): continue
        prefix=f'Profile {other}' if same_name else f'Destination channel already configured in profile {other}'
        if p.name=='config.archived.yaml': raise ValueError(prefix+' is archived. Restore it, or complete permanent deletion before re-adding.')
        if p.name=='config.deleting.yaml': raise ValueError(prefix+' has an interrupted deletion. Retry permanent deletion in Channel lifecycle; do not remove its database manually.')
        raise ValueError(prefix+' is active. Use the existing profile or archive and delete it first.')
    locations=(root/'data/profiles'/name,root/'credentials/profiles'/name,root/'data/creator_jobs'/name,root/'data/creator_assets'/name)
    for location in locations:
        no_links(location)
        # Detect ambiguous case variants even on Linux (and old manually created names).
        if location.parent.is_dir():
            for entry in location.parent.iterdir():
                if entry.name.casefold()==name and entry.name!=name:
                    raise ValueError('Conflicting profile directory spelling: '+entry.relative_to(root).as_posix()+'. Inspect it before re-adding.')
        if not location.exists(): continue
        if not location.is_dir(): raise ValueError('Unexpected profile path: '+location.relative_to(root).as_posix())
        # An empty directory or tree of empty directories is harmless. Keep it.
        pending=[location]
        while pending:
            for folder in pending.pop().iterdir():
                no_links(folder)
                if not folder.is_dir():
                    raise ValueError('Leftover profile data in '+location.relative_to(root).as_posix()+'. Creation blocked to protect old credentials, queues and media. Inspect or back up the leftovers before re-adding.')
                pending.append(folder)
    receipt=no_links(root/'data/channel_identity'/(name+'.json'))
    if receipt.exists(): raise ValueError('Leftover channel identity receipt. Inspect or back it up before re-adding; no data was removed.')
    return name


def create_profile(root, name, channel, template, max_per_day=3, interval_hours=4, *, require_consent=False, private_sources=False, portable_paths=False):
    from pipeline.application_lock import ApplicationLock
    from pipeline.workspace_auth import no_links
    root=no_links(root); name=normalize_name(name)
    if not isinstance(channel,str) or not CHANNEL.fullmatch(channel): raise ValueError('Expected a YouTube UC channel ID')
    with ApplicationLock(root/'data'/'profile_creation.lock'):
        check_slot(root,name,channel)
        return _create_profile(root,name,channel,template,max_per_day,interval_hours,require_consent=require_consent,private_sources=private_sources,portable_paths=portable_paths)


def _create_profile(root, name, channel, template, max_per_day=3, interval_hours=4, *, require_consent=False, private_sources=False, portable_paths=False):
    if not CHANNEL.fullmatch(channel): raise ValueError('Expected a YouTube UC channel ID')
    if type(max_per_day) is not int or not 1<=max_per_day<=24 or not 0<=interval_hours<=168:
        raise ValueError('Invalid upload limits')
    location=root/'data'/'profiles'/name
    output=location/'config.yaml'
    from pipeline.release_guard import restricted
    if private_sources and restricted(root):
        raise ValueError("YouTube acquisition is unavailable in the restricted distribution or managed workspace.")
    require_consent = require_consent or private_sources or restricted(root)
    config=copy.deepcopy(template)
    # Never inherit another profile’s acknowledgement.
    config.pop('privacy_notice', None)
    if require_consent:
        config['privacy_consent_required']=True
        config['source_acquisition']='legacy_development' if private_sources else 'local_only'
    def path(*parts):
        if portable_paths:
            return ('data/profiles/' + name + '/' + '/'.join(parts)).replace('\\', '/')
        return str(location.joinpath(*parts))
    cred_client = ('credentials/profiles/' + name + '/client_secrets.json') if portable_paths else str(root/'credentials'/'profiles'/name/'client_secrets.json')
    cred_token = ('credentials/profiles/' + name + '/token.json') if portable_paths else str(root/'credentials'/'profiles'/name/'token.json')
    ig_token = ('credentials/profiles/' + name + '/ig_token.json') if portable_paths else str(root/'credentials'/'profiles'/name/'ig_token.json')
    config.setdefault('source_monitor',{}).update(enabled=False,sources_file=path('sources.yaml'),database_path=path('database','source_registry.db'))
    config.setdefault('processing',{}).update(enabled=False,auto_enqueue=False,auto_process=False,database_path=path('database','processing_queue.db'),workspace_directory=path('processing'),log_directory=path('logs','processing'),worker_id='worker-'+name)
    config.setdefault('publishing',{}).update(enabled=True,auto_approve=False,auto_upload=False,channel_id=name,database_path=path('database','publishing_queue.db'),storage_directory=path('publishing_store'),worker_lock=path('database','publishing_worker.lock'),log_directory=path('logs'),max_uploads_per_day=max_per_day,upload_interval_hours=interval_hours,privacy_status='private')
    config.setdefault('youtube',{}).update(expected_channel_id=channel,client_secrets=cred_client,token_path=cred_token,privacy_status='private',notify_subscribers=False)
    config.setdefault('instagram',{}).update(enabled=False,auto_upload=False,pause_uploads=False,max_uploads_per_day=3,upload_interval_hours=4,api_version='v22.0',share_to_feed=True,token_path=ig_token,worker_lock=path('database','instagram_worker.lock'))
    config.setdefault('orchestrator',{}).update(enabled=False,instance_lock=path('database','orchestrator.lock'),state_file=path('database','orchestrator_state.json'),log_directory=path('logs','orchestrator'))
    config['orchestrator'].setdefault('services',{})['publishing_worker']=False
    config.setdefault('ingestion',{})['download_directory']=path('raw')
    for settings in (config.setdefault('paths',{}),config.setdefault('pipeline',{}).setdefault('paths',{})):
        for key in ('raw','audio','transcripts','highlights','clips','subtitles','metadata'):
            settings[key]=path(key)
    config['duplicates']={'enabled':True}
    config.setdefault('editing_v12',{}).update(enabled=True,pause_uploads=True,default_music='__auto__',default_music_volume=0.05,sfx_enabled=True,sfx_volume=0.22)
    if require_consent:
        config['editing_v12'].update(playlist_enabled=False, playlists={})
    config.setdefault('editing_v12',{}).setdefault('niche','mixed')
    lang=str(config.get('transcription',{}).get('language','auto')).strip().lower()
    if lang in ('original','detect','autodetect',''): lang='auto'
    elif lang=='english': lang='en'
    elif lang=='hindi': lang='hi'
    if lang not in ('auto','en','hi') and not re.fullmatch(r'[a-z]{2,3}',lang): lang='auto'
    config.setdefault('transcription',{})['language']=lang
    config['automation_policy']={'enabled':False,'mode':'review','min_duration':30,'max_duration':45,'language':lang}
    config.setdefault('lifecycle',{}).update(schedule=False,schedule_channel=None,cleanup=False,protect=True)
    from pipeline.workspace_auth import account_record
    account=account_record(root)
    if account is not None: config['lifecycle']['publish_timezone']=account['timezone']
    config.setdefault('analytics',{})['enabled']=False
    config['orchestrator']['services']['analytics']=False
    config.setdefault('pipeline',{})['version']='1.2.0-alpha'
    config.setdefault('project',{})['version']='1.2.0-alpha'
    location.mkdir(parents=True,exist_ok=True,mode=0o700)
    # Exclusive writes: never replace an existing configuration or source list.
    created=[]
    try:
        for dest,text in ((location/'sources.yaml','version: 1\nsources: []\n'),(output,yaml.safe_dump(config,sort_keys=False,allow_unicode=True))):
            with dest.open('x',encoding='utf-8') as f:
                created.append(dest); f.write(text)
    except BaseException:
        for dest in reversed(created): dest.unlink(missing_ok=True)
        raise
    return output
