"""Unified command-line entry point for the alpha application."""
import argparse
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
import yaml

ROOT=Path(__file__).resolve().parent


def doctor(config_path):
    config=yaml.safe_load(Path(config_path).read_text(encoding='utf-8'))
    from pipeline.source_config import SourceConfigManager
    settings=config.get('source_monitor',{})
    result={'python':sys.version.split()[0], 'ffmpeg':bool(shutil.which('ffmpeg')), 'ffprobe':bool(shutil.which('ffprobe'))}
    result['dependencies']={name:importlib.util.find_spec(name) is not None for name in ('cv2','numpy','soundfile','faster_whisper','ctranslate2','yt_dlp','googleapiclient','httplib2','yaml','python_multipart','PIL')}
    try:
        sources=SourceConfigManager(settings.get('sources_file','sources.yaml')).load()
        result['sources']={'total':len(sources),'enabled':sum(s.enabled for s in sources),'enabled_and_authorized':sum(s.enabled and s.reuse_authorized for s in sources)}
    except Exception as e: result['sources']={'error':type(e).__name__}
    p=config.get('processing',{}); pub=config.get('publishing',{}); orch=config.get('orchestrator',{}); yt=config.get('youtube',{})
    result['automation']={'orchestrator':orch.get('enabled') is True,'processing':p.get('enabled') is True and p.get('auto_process') is True,'auto_enqueue':p.get('auto_enqueue') is True,'auto_upload':pub.get('auto_upload') is True,'auto_approve':pub.get('auto_approve') is True,'expected_destination_configured':bool(yt.get('expected_channel_id')),'duplicate_review':config.get('duplicates',{}).get('enabled') is True,'analytics_polling':config.get('analytics',{}).get('enabled') is True}
    result['warnings']=[]
    if result['automation']['auto_upload'] and not result['automation']['expected_destination_configured']: result['warnings'].append('Automatic uploading requires expected destination channel.')
    if result['automation']['auto_approve']: result['warnings'].append('Manual approval is recommended; the automated handoff always requests review.')
    if result['sources'].get('enabled_and_authorized',0)==0: result['warnings'].append('No enabled source with confirmed reuse rights. Automated processing should remain disabled.')
    if config.get('transcription',{}).get('device')=='cuda': result['warnings'].append('CUDA inference is not exercised by doctor.')
    print(json.dumps(result,indent=2))
    return int(not (result['ffmpeg'] and result['ffprobe'] and all(result['dependencies'].values()) and 'error' not in result['sources']))


def configure(config_path):
    """Append only missing feature sections; preserve all existing values and comments."""
    path=Path(config_path)
    if not path.exists(): raise FileNotFoundError('Existing local configuration required; copy config.example.yaml first.')
    text=path.read_text(encoding='utf-8-sig'); data=yaml.safe_load(text)
    if not isinstance(data,dict): raise ValueError('Configuration must be a mapping')
    new={}
    for key,value in {'duplicates':{'enabled':True},'highlights_v3':{'visual_weight':.20,'lexical_weight':.10},'analytics':{'enabled':False,'poll_interval_seconds':3600}}.items():
        if key not in data: new[key]=value
    if new:
        candidate=text.rstrip()+'\n\n# Advanced alpha features (existing automation switches unchanged).\n'+yaml.safe_dump(new,sort_keys=False)
        parsed=yaml.safe_load(candidate)
        if any(parsed.get(k)!=v for k,v in data.items()): raise RuntimeError('Configuration preservation check failed')
        temp=path.with_name(path.name+'.setup.tmp')
        # The local config and temporary copy may contain local identifiers; do not print them.
        try:
            temp.write_text(candidate,encoding='utf-8'); temp.replace(path)
        finally: temp.unlink(missing_ok=True)
    print('Feature settings prepared. Existing authorization and upload switches are unchanged.')


def main():
    p=argparse.ArgumentParser(description='ClipForge AI — local autonomous alpha')
    p.add_argument('--config',default='config.yaml'); sub=p.add_subparsers(dest='mode',required=True)
    sub.add_parser('doctor'); sub.add_parser('configure'); sub.add_parser('status')
    run=sub.add_parser('run'); run.add_argument('--execute',action='store_true')
    dash=sub.add_parser('dashboard'); dash.add_argument('--port',type=int,default=8765); dash.add_argument('--allow-control',action='store_true')
    master=sub.add_parser('master'); master.add_argument('--port',type=int,default=8772); master.add_argument('--autostart',action='store_true')
    a=p.parse_args(); config=Path(a.config).resolve(); os.chdir(ROOT)
    if a.mode=='master':
        from pipeline.master_dashboard import serve
        serve(ROOT,a.port,a.autostart); return 0
    if a.mode=='configure': configure(config); return 0
    if a.mode=='doctor': return doctor(config)
    if a.mode=='status':
        from pipeline.orchestrator_state import OrchestratorState
        settings=yaml.safe_load(config.read_text(encoding='utf-8')).get('orchestrator',{})
        state=OrchestratorState.read(settings.get('state_file','database/orchestrator_state.json')) or {}
        print(json.dumps({'recorded_status':state.get('status','unknown'),'recorded_at':state.get('updated_at'),'services':{k:v.get('status') for k,v in state.get('services',{}).items()}},indent=2)); return 0
    if a.mode=='dashboard':
        from pipeline.dashboard import serve
        serve(ROOT,config,a.port,a.allow_control); return 0
    if not a.execute: p.error('Starting the configured workflow requires run --execute')
    from pipeline.orchestrator import ClipForgeOrchestrator
    ClipForgeOrchestrator(config).run_continuous(); return 0

if __name__=='__main__': raise SystemExit(main())
