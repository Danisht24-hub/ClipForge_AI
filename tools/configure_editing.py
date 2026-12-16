"""Configure local, channel-bound editing options. Never changes public consent."""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from contextlib import ExitStack
import yaml
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from pipeline.application_lock import ApplicationLock
from pipeline.automation_ui import write_yaml


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--config',default='config.yaml'); p.add_argument('--niche',choices=['mixed','gaming','podcast']); p.add_argument('--watermark',type=Path); p.add_argument('--playlist',action='append',default=[],metavar='CATEGORY=PLAYLIST_ID'); p.add_argument('--playlist-auth',action='store_true'); p.add_argument('--pause',action='store_true'); p.add_argument('--cpu',action='store_true'); p.add_argument('--require-review',action='store_true'); a=p.parse_args()
    path=Path(a.config).resolve(); c=yaml.safe_load(path.read_text(encoding='utf-8-sig')); pub=c['publishing']; channel=pub.get('channel_id','default')
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',channel): raise ValueError('Invalid profile')
    with ExitStack() as stack:
        for lock in (c['orchestrator']['instance_lock'],pub['worker_lock'],ROOT/'data'/'shared_processing.lock'):
            stack.enter_context(ApplicationLock(lock))
        opts=c.setdefault('editing_v12',{}); opts['enabled']=True;opts.setdefault('pause_uploads',True)
        if a.niche: opts['niche']=a.niche
        if a.pause: opts['pause_uploads']=True
        if a.require_review: opts['require_manual_review']=True
        if a.watermark:
            from PIL import Image
            with Image.open(a.watermark) as im:
                if im.format!='PNG' or max(im.size)>4096: raise ValueError('PNG, maximum 4096px required')
                dest=ROOT/'data'/'creator_assets'/channel/'watermark.png';dest.parent.mkdir(parents=True,exist_ok=True); im.convert('RGBA').save(dest)
            opts['watermark']=str(dest.relative_to(ROOT));opts['watermark_opacity']=.70
        for entry in a.playlist:
            category,sep,pid=entry.partition('=')
            if not sep or category not in ('gaming','irl','podcast','reaction','general','default') or not re.fullmatch(r'[A-Za-z0-9_-]{10,100}',pid): raise ValueError('Use CATEGORY=PLAYLIST_ID')
            opts.setdefault('playlists',{})[category]=pid
        if a.playlist_auth:
            from pipeline.playlist_assignment import verified_api
            api=verified_api(c,interactive=True)
            try:
                for pid in opts.get('playlists',{}).values():
                    rows=api.playlists().list(part='snippet',id=pid).execute().get('items',[])
                    if len(rows)!=1 or rows[0]['snippet']['channelId']!=c['youtube']['expected_channel_id']: raise ValueError('Playlist ownership not verified')
            finally:
                if hasattr(api,'close'): api.close()
            opts['playlist_enabled']=True
        if a.cpu: c['transcription'].update(device='cpu',compute_type='int8');c['video']['encoder']='libx264';c['transcription']['local_files_only']=True
        write_yaml(path,c)
    print('Editing settings saved; restart the master dashboard to reload changes. Upload consent unchanged.')

if __name__=='__main__': main()
