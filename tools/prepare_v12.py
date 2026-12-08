"""Hold legacy backlog/recovery for every configured profile. No remote changes."""
import argparse
import json
import sys
from contextlib import ExitStack
from pathlib import Path
import yaml
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from pipeline.application_lock import ApplicationLock
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.intelligent_editing import eligible
from tools.hold_unreviewed_backlog import hold
from pipeline.master_dashboard import profile_configs,check_isolation


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--apply',action='store_true');a=p.parse_args();configs=profile_configs(ROOT);check_isolation(configs)
    for name,path in configs.items():
        c=yaml.safe_load(path.read_text(encoding='utf-8-sig'));pub=c['publishing'];db=Path(pub.get('database_path','database/publishing_queue.db'))
        if not db.is_file(): print(name+': no existing publishing database');continue
        with ExitStack() as stack:
            for lock in (c['orchestrator']['instance_lock'],pub['worker_lock']):stack.enter_context(ApplicationLock(lock))
            q=PublishingQueue(db);r=UploadRecoveryManager(db);cfg=dict(c,editing_v12=dict(c.get('editing_v12',{}),enabled=True,pause_uploads=False));held=[]
            for state in r.get_states():
                if state['state'] not in ('uploading','retry_wait'):continue
                clip=q.get_clip(state['queue_id'])
                if clip and clip['channel_id']==name and not eligible(cfg,clip):
                    held.append(clip['id'])
                    if a.apply:r.require_reconciliation(clip['id'],'Legacy editing evidence missing; manual remote verification required.')
            moved=hold(db,name,a.apply)
            print(json.dumps({'profile':name,'legacy_recovery_held' if a.apply else 'legacy_recovery_to_hold':held,'approved_moved_to_review' if a.apply else 'approved_to_hold':moved}))
    print('No remote requests, media deletions, upload resets, or changes to confirmed schedules.')

if __name__=='__main__':main()
