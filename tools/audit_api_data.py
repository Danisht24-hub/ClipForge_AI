"""Read-only local compliance inventory; no Google requests or token contents."""
import argparse
import os
import sys
from pathlib import Path
from contextlib import closing
import sqlite3

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline import channel_lifecycle as cl
from pipeline.api_data_retention import inspect
from pipeline.local_source_policy import local_only
from pipeline.privacy_consent import accepted, allowed
from pipeline.token_store import encrypted


def audit(root):
    os.chdir(root)
    for name,path in cl.configurations(root).items():
        c=cl.read_config(path); pub=c.get('publishing',{}); yt=c.get('youtube',{})
        print(f'\n=== {name} ({path.name}) ===')
        print('Local-only acquisition:',local_only(c),'| acknowledgement current:',accepted(c),'| operation allowed:',allowed(c))
        token=cl.local_path(root,yt.get('token_path','credentials/token.json'))
        for label,p in [('upload',token),('playlist',token.with_name('playlist_token.json'))]:
            try: state='missing' if not p.exists() else ('encrypted envelope' if encrypted(p) else 'plaintext / unknown')
            except (RuntimeError,OSError,ValueError): state='unavailable'
            print(label,'token:',state)
        try: print('Analytics:',inspect(c))
        except (sqlite3.Error,OSError,ValueError) as exc: print('Analytics inspection failed:',type(exc).__name__)
        try:
            db=cl.local_path(root,pub.get('database_path','database/publishing_queue.db'))
            if db.is_file():
                with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=5)) as con:
                    con.execute('PRAGMA query_only=ON')
                    rows=con.execute('''SELECT q.id,q.status,r.state,CASE WHEN COALESCE(NULLIF(q.youtube_video_id,''),NULLIF(r.youtube_video_id,''),'')=''  THEN 0 ELSE 1 END
                        FROM publishing_queue q LEFT JOIN upload_recovery r ON r.queue_id=q.id
                        WHERE q.channel_id=? AND (q.status='uploading' OR r.state IN ('uploading','reconciliation_required','retry_wait')) ORDER BY q.id''',(pub.get('channel_id','default'),)).fetchall()
                    print('Unresolved upload records (queue ID, status, recovery state, remote ID present):',rows)
        except (sqlite3.Error,OSError,ValueError) as exc: print('Queue inspection failed:',type(exc).__name__)
    print('\nLocal inventory only. Remaining API metadata, archived profiles, revocation erasure, backups and logs require further review. No changes made.')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--project',type=Path,default=ROOT);a=p.parse_args();audit(a.project.resolve())
