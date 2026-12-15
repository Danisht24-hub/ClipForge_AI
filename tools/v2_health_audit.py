"""Read-only, count-only operational health inventory; no tokens or remote requests."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline import channel_lifecycle as cl
from pipeline.workspace_auth import inside, no_links


def read_rows(root,cfg,section,key,default,table,columns):
    p=inside(root,cfg.get(section,{}).get(key,default))
    if not p.is_file():return []
    with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.execute('PRAGMA query_only=ON')
        if not db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',('table',table)).fetchone():return []
        schema={r[1] for r in db.execute('PRAGMA table_info('+table+')')}
        if not set(columns)<=schema:raise ValueError('Unexpected database schema')
        return db.execute('SELECT '+','.join(columns)+' FROM '+table).fetchall()


def age(stamp,now):
    try:
        t=datetime.fromisoformat(stamp)
        if t.utcoffset() is None:return None
        seconds=(now-t).total_seconds()
        return seconds if seconds>=0 else None
    except (ValueError,TypeError,OverflowError):return None


def audit(root,now=None):
    root=no_links(root);now=now or datetime.now(timezone.utc)
    configs=cl.configurations(root);out={'profiles':len(configs),'counts':{},'findings':[],'remote_status_verified':False}
    counts=Counter();channels=Counter();slots=Counter()
    for name,p in configs.items():
        try:
            cfg=cl.read_config(p);dest=cfg.get('youtube',{}).get('expected_channel_id')
            if dest:channels[dest]+=1
            counts['paused_profiles']+=int(cfg.get('editing_v12',{}).get('pause_uploads') is True)
            counts['archived_or_deleting_profiles']+=int(p.name!='config.yaml')
            for state,stamp in read_rows(root,cfg,'processing','database_path','database/processing_queue.db','processing_jobs',['status','heartbeat_at']):
                counts['processing_'+state]+=1
                if state=='running':
                    seconds=age(stamp,now)
                    counts['unknown_heartbeat' if seconds is None else 'stale_running_records' if seconds>=int(cfg.get('processing',{}).get('stale_job_timeout_seconds',180)) else 'recent_running_records']+=1
            for state, in read_rows(root,cfg,'publishing','database_path','database/publishing_queue.db','publishing_queue',['status']):counts['publishing_'+state]+=1
            for destid,stamp,confirmed,state in read_rows(root,cfg,'publishing','database_path','database/publishing_queue.db','upload_recovery',['destination_channel_id','publish_at','schedule_confirmed','state']):
                if state=='reconciliation_required':counts['reconciliation_required']+=1
                if not stamp:continue
                try: at=datetime.fromisoformat(stamp)
                except (ValueError,TypeError):counts['invalid_reservation']+=1;continue
                if at.utcoffset() is None:counts['invalid_reservation']+=1;continue
                if at>now:
                    counts['future_reservations']+=1
                    if not confirmed:counts['unconfirmed_future_reservations']+=1
                    if destid:slots[(destid,at.astimezone(timezone.utc))]+=1
        except (OSError,ValueError,TypeError,sqlite3.Error,KeyError,AttributeError):
            counts['profile_inventory_error']+=1
    counts['duplicate_destination_groups']=sum(v>1 for v in channels.values())
    counts['conflicting_future_slot_groups']=sum(v>1 for v in slots.values())
    out['counts']=dict(sorted(counts.items()))
    for key,label in [('stale_running_records','Recorded heartbeat stale; confirm workers stopped before recovery.'),('unknown_heartbeat','Malformed heartbeat; do not automatically recover.'),('publishing_uploading','Uploading records are not proof of concurrent uploads; reconcile before retry.'),('reconciliation_required','Unresolved remote upload; no automatic reset.'),('conflicting_future_slot_groups','Potential duplicate future slots; verify remotely without rescheduling.'),('duplicate_destination_groups','Multiple configured profiles target the same channel.'),('profile_inventory_error','Some local inventories failed; inspect offline.'),('unconfirmed_future_reservations','Future reservations require remote confirmation.')]:
        if counts[key]:out['findings'].append(label)
    return out


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--project',type=Path,default=ROOT);a=p.parse_args()
    print(json.dumps(audit(a.project.absolute()),indent=2));return 0

if __name__=='__main__':raise SystemExit(main())
