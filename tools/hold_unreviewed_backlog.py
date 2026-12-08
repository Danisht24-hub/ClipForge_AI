"""Move unattempted approved clips to review, without deleting media or touching YouTube.
Run from the project root with all workers stopped. Dry-run unless --apply.
"""
import argparse
import sqlite3
from contextlib import closing
import sys
from datetime import datetime, timezone
from pathlib import Path
import yaml
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline.application_lock import ApplicationLock


def hold(db,channel,apply=False):
    db=Path(db)
    if not db.is_file(): raise FileNotFoundError('Existing publishing database required')
    with closing(sqlite3.connect(db,timeout=15)) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        has_recovery=conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='upload_recovery'").fetchone()
        predicate="channel_id=? AND status='approved' AND youtube_video_id IS NULL AND COALESCE(attempts,0)=0"
        if has_recovery: predicate+=' AND NOT EXISTS (SELECT 1 FROM upload_recovery r WHERE r.queue_id=publishing_queue.id)'
        ids=[r[0] for r in conn.execute('SELECT id FROM publishing_queue WHERE '+predicate,(channel,))]
        if apply:
            conn.execute("UPDATE publishing_queue SET status='pending_review',updated_at=? WHERE "+predicate,(datetime.now(timezone.utc).isoformat(),channel))
        return ids


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--config',default='config.yaml'); p.add_argument('--apply',action='store_true'); a=p.parse_args()
    config=yaml.safe_load(Path(a.config).read_text(encoding='utf-8')); pub=config['publishing']; orch=config['orchestrator']
    with ApplicationLock(orch.get('instance_lock','database/orchestrator.lock')),ApplicationLock(pub.get('worker_lock','database/publishing_worker.lock')):
        ids=hold(pub.get('database_path','database/publishing_queue.db'),pub.get('channel_id','default'),a.apply)
    print(('Moved to pending_review' if a.apply else 'Would move to pending_review')+f': {len(ids)} clips; queue IDs: {ids}')
    print('Previously uploaded, attempted, or recovery-tracked clips were not changed. Review these separately. No media deleted or YouTube requests sent.')

if __name__=='__main__': main()
