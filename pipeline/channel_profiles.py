"""Isolated channel profiles. The existing default configuration is not changed."""
import copy
import re
from pathlib import Path
import yaml

NAME = re.compile(r'[a-z][a-z0-9_-]{0,31}\Z')
CHANNEL = re.compile(r'UC[A-Za-z0-9_-]{22}\Z')


def create_profile(root, name, channel, template, max_per_day=3, interval_hours=4):
    root=Path(root).resolve()
    if not NAME.fullmatch(name) or name=='default': raise ValueError('Invalid or reserved profile name')
    if not CHANNEL.fullmatch(channel): raise ValueError('Expected a YouTube UC channel ID')
    if type(max_per_day) is not int or not 1<=max_per_day<=20 or not 0<=interval_hours<=168:
        raise ValueError('Invalid upload limits')
    location=root/'data'/'profiles'/name
    output=location/'config.yaml'
    candidates=[root/n for n in ('config.yaml','config.archived.yaml','config.deleting.yaml')]+[p for n in ('config.yaml','config.archived.yaml','config.deleting.yaml') for p in location.parent.glob('*/'+n)]
    for candidate in candidates:
        if candidate.is_file():
            other=yaml.safe_load(candidate.read_text(encoding='utf-8')) or {}
            if other.get('youtube',{}).get('expected_channel_id')==channel:
                raise ValueError('Destination channel already configured')
    config=copy.deepcopy(template)
    def path(*parts): return str(location.joinpath(*parts))
    config.setdefault('source_monitor',{}).update(enabled=False,sources_file=path('sources.yaml'),database_path=path('database','source_registry.db'))
    config.setdefault('processing',{}).update(enabled=False,auto_enqueue=False,auto_process=False,database_path=path('database','processing_queue.db'),workspace_directory=path('processing'),log_directory=path('logs','processing'),worker_id='worker-'+name)
    config.setdefault('publishing',{}).update(enabled=True,auto_approve=False,auto_upload=False,channel_id=name,database_path=path('database','publishing_queue.db'),storage_directory=path('publishing_store'),worker_lock=path('database','publishing_worker.lock'),log_directory=path('logs'),max_uploads_per_day=max_per_day,upload_interval_hours=interval_hours,privacy_status='private')
    config.setdefault('youtube',{}).update(expected_channel_id=channel,client_secrets=str(root/'credentials'/'profiles'/name/'client_secrets.json'),token_path=str(root/'credentials'/'profiles'/name/'token.json'),privacy_status='private',notify_subscribers=False)
    config.setdefault('orchestrator',{}).update(enabled=False,instance_lock=path('database','orchestrator.lock'),state_file=path('database','orchestrator_state.json'),log_directory=path('logs','orchestrator'))
    config['orchestrator'].setdefault('services',{})['publishing_worker']=False
    config.setdefault('ingestion',{})['download_directory']=path('raw')
    for settings in (config.setdefault('paths',{}),config.setdefault('pipeline',{}).setdefault('paths',{})):
        for key in ('raw','audio','transcripts','highlights','clips','subtitles','metadata'):
            settings[key]=path(key)
    config['duplicates']={'enabled':True}
    config.setdefault('editing_v12',{}).update(enabled=True,pause_uploads=True)
    config.setdefault('editing_v12',{}).setdefault('niche','mixed')
    config['automation_policy']={'enabled':False,'mode':'review','min_duration':30,'max_duration':60}
    config.setdefault('lifecycle',{}).update(schedule=False,schedule_channel=None,cleanup=False,protect=True)
    config.setdefault('analytics',{})['enabled']=False
    config['orchestrator']['services']['analytics']=False
    config.setdefault('pipeline',{})['version']='1.2.0-alpha'
    config.setdefault('project',{})['version']='1.2.0-alpha'
    location.mkdir(parents=True,exist_ok=False)
    (location/'sources.yaml').write_text('version: 1\nsources: []\n',encoding='utf-8')
    output.write_text(yaml.safe_dump(config,sort_keys=False,allow_unicode=True),encoding='utf-8')
    return output
