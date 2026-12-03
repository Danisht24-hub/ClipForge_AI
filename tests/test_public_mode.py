from pipeline.automation_ui import build_config
from pipeline.automation_policy import publishing_privacy
from pipeline.upload_recovery import UploadRecoveryManager
from pathlib import Path
import tempfile,sqlite3
from contextlib import closing

def rejects(fn):
    try: fn()
    except (ValueError,RuntimeError): return
    raise AssertionError('Expected refusal')

def main():
    cid='UC'+'a'*22
    raw=dict(channel_id=cid,channel_name='Gaming',mode='automatic_public',confirm_upload='yes',confirm_public='yes')
    rejects(lambda:build_config({},raw,None))
    rejects(lambda:build_config({},dict(raw,confirm_public='no'),cid))
    cfg=build_config({},raw,cid)
    assert publishing_privacy(cfg)=='public'
    assert publishing_privacy(build_config(cfg,dict(raw,mode='automatic_private'),cid))=='private'
    cfg['automation_policy']['public_channel_consent']='wrong'
    rejects(lambda:publishing_privacy(cfg))
    with tempfile.TemporaryDirectory() as tmp:
        db=Path(tmp)/'queue.db'
        with closing(sqlite3.connect(db)) as con, con:
            con.execute('CREATE TABLE publishing_queue (id INTEGER PRIMARY KEY,status TEXT,video_hash TEXT,youtube_video_id TEXT,attempts INTEGER,updated_at TEXT)')
            con.execute("INSERT INTO publishing_queue VALUES (1,'approved','hash',NULL,0,NULL)")
        r=UploadRecoveryManager(db)
        args=dict(queue_id=1,stored_path='fixture.mp4',video_hash='hash',total_bytes=100,destination_channel_id=cid)
        assert r.begin_attempt(**args,privacy_status='public')['privacy_status']=='public'
        with closing(sqlite3.connect(db)) as con, con: con.execute("UPDATE upload_recovery SET state='ready' WHERE queue_id=1")
        rejects(lambda:r.begin_attempt(**args,privacy_status='private'))
        assert r.begin_attempt(**args,privacy_status='public')['privacy_status']=='public'
    print('PASS: public consent, channel binding, private fallback and persistent privacy-safe retries')

if __name__=='__main__': main()
