import argparse
import json
from pathlib import Path
import yaml
from pipeline.channel_profiles import create_profile, NAME


def main():
    root=Path(__file__).resolve().parent
    parser=argparse.ArgumentParser(description='Manage isolated ClipForge channel profiles')
    sub=parser.add_subparsers(dest='command',required=True)
    create=sub.add_parser('create'); create.add_argument('name'); create.add_argument('channel_id'); create.add_argument('--max-per-day',type=int,default=3); create.add_argument('--interval-hours',type=float,default=4)
    sub.add_parser('list')
    auth=sub.add_parser('auth'); auth.add_argument('name')
    args=parser.parse_args()
    if args.command=='create':
        template=yaml.safe_load((root/'config.example.yaml').read_text(encoding='utf-8'))
        print(create_profile(root,args.name,args.channel_id,template,args.max_per_day,args.interval_hours))
    elif args.command=='list':
        print(json.dumps([p.parent.name for p in sorted((root/'data'/'profiles').glob('*/config.yaml'))],indent=2))
    else:
        if not NAME.fullmatch(args.name): parser.error('Invalid profile name')
        from pipeline.youtube_auth import YouTubeAuth
        settings=yaml.safe_load((root/'data'/'profiles'/args.name/'config.yaml').read_text(encoding='utf-8'))['youtube']
        auth=YouTubeAuth(settings['client_secrets'],settings['token_path'])
        info=auth.get_channel_info(auth.authenticate(interactive=True))
        if info['channel_id']!=settings['expected_channel_id']:
            raise RuntimeError('Wrong authenticated destination; remove this profile token and authenticate again.')
        print('Destination verified:',info['channel_id'])

if __name__=='__main__': main()
