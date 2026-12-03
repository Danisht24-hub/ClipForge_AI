import argparse
import json
from pathlib import Path
import yaml
from pipeline.duplicate_intelligence import DuplicateIndex
from pipeline.application_lock import ApplicationLock


def main():
    p=argparse.ArgumentParser(description='Inspect or explicitly acknowledge potential duplicate clips')
    p.add_argument('--config',default='config.yaml'); sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('list'); sub.add_parser('scan'); review=sub.add_parser('review'); review.add_argument('queue_id',type=int); review.add_argument('--confirm',action='store_true')
    a=p.parse_args(); settings=yaml.safe_load(Path(a.config).read_text(encoding='utf-8'))['publishing']
    idx=DuplicateIndex(settings.get('database_path','database/publishing_queue.db'))
    if a.command=='list': print(json.dumps(idx.list(),indent=2)); return
    with ApplicationLock(settings.get('worker_lock','database/publishing_worker.lock')):
        if a.command=='scan':
            from pipeline.upload_recovery import UploadRecoveryManager
            recovery=UploadRecoveryManager(idx.queue.database_path)
            errors=[]
            for clip in idx.queue.get_clips():
                if clip['status']=='rejected': continue
                state=recovery.get_state(clip['id'])
                if state and state.get('stored_path'): clip=dict(clip,video_path=state['stored_path'])
                elif not Path(clip['video_path']).is_file():
                    clip=dict(clip,video_path=str(Path(settings.get('storage_directory','output/publishing_store'))/(clip['video_hash']+Path(clip['video_path']).suffix.lower())))
                try: idx.inspect(clip)
                except Exception as e: errors.append({'queue_id':clip['id'],'error':type(e).__name__})
            print(json.dumps({'assessments':idx.list(),'errors':errors},indent=2))
            if errors: raise SystemExit(1)
        else:
            if not a.confirm: p.error('Review the matched clips and specify --confirm')
            if not idx.review(a.queue_id): p.error('Unknown fingerprint record')
            print('Duplicate review acknowledged; normal publishing approval and authorization are still required.')

if __name__=='__main__': main()
