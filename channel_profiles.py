import argparse
import json
from pathlib import Path
import yaml
from pipeline.channel_profiles import create_profile, NAME, normalize_name, check_slot


def main():
    root=Path(__file__).resolve().parent
    parser=argparse.ArgumentParser(description='Manage isolated ClipForge channel profiles')
    sub=parser.add_subparsers(dest='command',required=True)
    create=sub.add_parser('create'); create.add_argument('name'); create.add_argument('channel_id'); create.add_argument('--max-per-day',type=int,default=3); create.add_argument('--interval-hours',type=float,default=4)
    create.add_argument('--private-sources',action='store_true',help='Enable authorized YouTube sources in private development mode; only use with content rights and applicable platform permission')
    sub.add_parser('list')
    inspect=sub.add_parser('inspect',help='Read-only profile creation preflight'); inspect.add_argument('name'); inspect.add_argument('--channel-id')
    auth=sub.add_parser('auth'); auth.add_argument('name')
    args=parser.parse_args()
    if args.command=='create':
        template=yaml.safe_load((root/'config.example.yaml').read_text(encoding='utf-8'))
        from pipeline.application_lock import ApplicationLock
        with ApplicationLock(root/'data/master.lock'):
            print(create_profile(root,args.name,args.channel_id,template,args.max_per_day,args.interval_hours,require_consent=True,private_sources=args.private_sources))
    elif args.command=='inspect':
        try:
            print('Available profile name:',check_slot(root,args.name,args.channel_id))
        except (ValueError,OSError) as e:
            parser.exit(1,'Profile check: '+str(e)+'\n')
    elif args.command=='list':
        print(json.dumps([p.parent.name for p in sorted((root/'data'/'profiles').glob('*/config.yaml'))],indent=2))
    else:
        name=normalize_name(args.name)
        from pipeline.privacy_consent import require
        from pipeline.channel_connection import check_remote
        from pipeline.application_lock import ApplicationLock
        from pipeline.channel_lifecycle import configurations, read_config, lock_paths
        from types import SimpleNamespace
        from contextlib import ExitStack
        import threading
        with ExitStack() as stack:
            stack.enter_context(ApplicationLock(root/'data/master.lock'))
            path=configurations(root).get(name)
            if path is None or path.name!='config.yaml': raise ValueError('Select an active profile')
            config=read_config(path); require(config)
            for lock in sorted(lock_paths(root,config),key=str): stack.enter_context(ApplicationLock(lock))
            app=SimpleNamespace(root=root,channel=name,config=config,config_path=path,original=path.read_bytes(),control_lock=threading.RLock())
            yt=config['youtube']; info=check_remote(app,dict(yt,_force_consent=True),True)
            if info.get('channel_id')!=yt.get('expected_channel_id'):
                raise RuntimeError('Wrong authenticated destination; existing grant was not replaced.')
            print('Destination verified:',info['channel_id'])

if __name__=='__main__': main()
