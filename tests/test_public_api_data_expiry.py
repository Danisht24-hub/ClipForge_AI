"""Offline fixtures for restricted settled-upload metadata minimization."""
import sqlite3
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timedelta, timezone
from contextlib import closing
import yaml
from pipeline.api_data_retention import expire_settled_public_uploads
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.release_guard import MARKER, MARKER_TEXT

NOW=datetime.now(timezone.utc)
OLD=(NOW-timedelta(days=30)).isoformat()
FRESH=(NOW-timedelta(days=1)).isoformat()
DEST='UC'+'a'*22

def fixture(root):
    (root/MARKER).write_text(MARKER_TEXT)
    cfg={'source_acquisition':'local_only','publishing':{'channel_id':'default','database_path':'database/publishing_queue.db'},'youtube':{'expected_channel_id':DEST}}
    (root/'config.yaml').write_text(yaml.safe_dump(cfg))
    path=root/'database/publishing_queue.db'
    PublishingQueue(path);UploadRecoveryManager(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute('CREATE TABLE analytics_snapshots(id INTEGER PRIMARY KEY,queue_id INTEGER,observed_at TEXT)')
        db.commit()
    return cfg,path

def insert(db,n,stamp=OLD,*,qstatus='uploaded',state='completed',schedule=None,confirmed=0,visibility=0,session=None,owner='default',local=True,video=None):
    vid=video or ('v'+str(n).zfill(10)); h=str(n).zfill(64)
    db.execute('''INSERT INTO publishing_queue(id,clip_id,video_hash,video_path,title,channel_id,status,youtube_video_id,youtube_url,created_at,updated_at)
      VALUES (?,?,?,?,?,?,?,?,?,?,?)''',(n,'clip'+str(n),h,'local.mp4','Local title',owner,qstatus,vid,'https://www.youtube.com/watch?v='+vid,stamp,FRESH))
    db.execute('''INSERT INTO upload_recovery(queue_id,state,destination_channel_id,youtube_video_id,created_at,updated_at,completed_at,publish_at,schedule_confirmed,visibility_hold,session_uri,video_hash)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',(n,state,DEST,vid,stamp,FRESH,stamp if state=='completed' else None,schedule,confirmed,visibility,session,h))
    if local:
        receipt={'version':1,'origin':'user_supplied_local','sha256':h,'confirmed_at':stamp}
        db.execute('INSERT INTO local_source_receipts VALUES (?,?,?,?)',(n,owner,h,json.dumps(receipt)))
    db.execute('INSERT INTO analytics_snapshots(queue_id,observed_at) VALUES (?,?)',(n,FRESH))

def main():
    with TemporaryDirectory() as tmp:
        root=Path(tmp).resolve(); cfg,path=fixture(root)
        with closing(sqlite3.connect(path)) as db:
            insert(db,1)
            insert(db,2,FRESH)
            insert(db,3,visibility=1)
            insert(db,4,schedule=(NOW+timedelta(days=1)).isoformat(),confirmed=1)
            insert(db,5,qstatus='uploading',state='retry_wait',session='https://fixture.invalid/session')
            insert(db,6,local=False)
            insert(db,7,schedule=(NOW-timedelta(days=2)).isoformat(),confirmed=1)
            insert(db,8,schedule=(NOW-timedelta(days=2)).isoformat(),confirmed=0)
            db.commit()
        result=expire_settled_public_uploads(root,cfg,NOW)
        assert result=={'applicable':True,'expired':2,'held':5},result
        with closing(sqlite3.connect(path)) as db:
            assert db.execute('SELECT id FROM publishing_queue WHERE youtube_video_id IS NULL ORDER BY id').fetchall()==[(1,),(7,)]
            assert db.execute('SELECT status,video_hash,title FROM publishing_queue WHERE id=1').fetchone()==('uploaded','1'.zfill(64),'Local title')
            assert db.execute('SELECT state,completed_at,destination_channel_id,publish_at,youtube_video_id FROM upload_recovery WHERE queue_id=7').fetchone()==('completed',OLD,None,None,None)
            assert db.execute('SELECT queue_id FROM api_metadata_expirations ORDER BY queue_id').fetchall()==[(1,),(7,)]
            assert db.execute('SELECT COUNT(*) FROM analytics_snapshots').fetchone()[0]==6
            assert db.execute('SELECT session_uri FROM upload_recovery WHERE queue_id=5').fetchone()[0]=='https://fixture.invalid/session'
        from pipeline.duplicate_intelligence import DuplicateIndex
        index=DuplicateIndex(path)
        with index.queue.connect() as db:
            db.execute('INSERT INTO clip_fingerprints VALUES (?,?,?,?)',(1,json.dumps({'hash':'1'.zfill(64),'shingles':[]}), '[]',0))
        clip=index.queue.get_clip(1)
        index.inspect(clip,historical=True) # no media or remote ID; local expiry receipt
        try: index.inspect(clip,historical=False)
        except (FileNotFoundError, ValueError): pass
        else: raise AssertionError('Current upload wrongly bypassed media check')
        assert expire_settled_public_uploads(root,cfg,NOW)=={'applicable':True,'expired':0,'held':5}
        assert expire_settled_public_uploads(root,dict(cfg,source_acquisition='legacy_development'),NOW)['applicable'] is False
        with closing(sqlite3.connect(path)) as db:
            insert(db,9,owner='other');db.commit()
        try: expire_settled_public_uploads(root,cfg,NOW)
        except ValueError as exc: assert 'Mixed-owner' in str(exc)
        else: raise AssertionError('Mixed-owner database not refused')
        with closing(sqlite3.connect(path)) as db:
            assert db.execute('SELECT youtube_video_id FROM publishing_queue WHERE id=9').fetchone()[0]
        (root/MARKER).unlink()
        assert expire_settled_public_uploads(root,cfg,NOW)['applicable'] is False
    print('PASS: restricted-only expiry, duplicate evidence, future/unconfirmed/ambiguous holds, idempotency, mixed-owner refusal.')
if __name__=='__main__':main()
