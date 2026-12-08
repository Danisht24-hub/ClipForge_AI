"""Seed and optionally enable automatic original music on profiles with no chosen track.
Run with all ClipForge processes stopped. Does not modify upload consent or queues.
"""
import argparse
import os
import shutil
import sys
from contextlib import ExitStack
from datetime import datetime,timezone
from pathlib import Path
import yaml
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline.application_lock import ApplicationLock
from pipeline.music_library import seed, AUTO
from pipeline.automation_ui import write_yaml
from pipeline.master_dashboard import profile_configs, check_isolation


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--apply',action='store_true');args=parser.parse_args()
    os.chdir(ROOT); profiles=profile_configs(ROOT);check_isolation(profiles)
    if not profiles: raise ValueError('No configured profiles found')
    locks={ROOT/'data/master.lock', ROOT/'data/shared_processing.lock', ROOT/'data/creator_jobs/creator.lock'}; plans=[]
    for name,path in profiles.items():
        raw=path.read_bytes();c=yaml.safe_load(raw.decode('utf-8-sig'));opts=c.setdefault('editing_v12',{})
        for group,key,default in [('orchestrator','instance_lock','database/orchestrator.lock'),('publishing','worker_lock','database/publishing_worker.lock')]: locks.add(Path(c.get(group,{}).get(key,default)).resolve())
        if opts.get('default_music'):
            print(f'{name}: existing music selection preserved')
        else:
            opts.update(default_music=AUTO,default_music_volume=.05 if opts.get('niche')=='podcast' or name=='podcast' else .07)
            plans.append((name,path,raw,c));print(f'{name}: automatic original instrumentals, gain {opts["default_music_volume"]}')
    if not args.apply:return 0
    with ExitStack() as stack:
        for lock in sorted(locks,key=str):stack.enter_context(ApplicationLock(lock))
        for _,path,raw,_ in plans:
            if path.read_bytes()!=raw: raise RuntimeError('Profile changed during setup; retry after stopping all processes')
        for name in profiles:
            target=ROOT/'data'/'creator_assets'/name/'music'
            if not target.resolve().is_relative_to(ROOT/'data'/'creator_assets'):raise ValueError('Unsafe music library directory')
            print(f'{name}: {seed(ROOT,target)} original tracks added')
        if plans:
            backup=ROOT/'logs'/('builtin_music_backup_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f'));backup.mkdir(parents=True,exist_ok=False)
            for name,path,raw,c in plans: (backup/(name+'.yaml')).write_bytes(raw)
            done=[]
            try:
                for name,path,raw,c in plans:write_yaml(path,c);done.append((name,path))
            except BaseException:
                for name,path in reversed(done):shutil.copy2(backup/(name+'.yaml'),path)
                raise
    print('Music setup complete. Existing source overrides and upload gates unchanged.')
    return 0

if __name__=='__main__':raise SystemExit(main())
