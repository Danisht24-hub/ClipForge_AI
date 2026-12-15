"""Offline boundary, isolation and cache retention fixtures."""
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timedelta, timezone
from contextlib import closing
from types import SimpleNamespace
import sqlite3, json, yaml
from pipeline.compliance_maintenance import maintain_profile, erase_authorized_analytics, audit_profile
from pipeline.channel_connection import saved_identity
from pipeline.api_data_retention import current
from pipeline import channel_lifecycle as cl


def main():
    now=datetime.now(timezone.utc)
    with TemporaryDirectory() as tmp:
        root=Path(tmp).resolve(); (root/'data/profiles/other').mkdir(parents=True)
        (root/'data/channel_identity').mkdir()
        configs={'default':root/'config.yaml','other':root/'data/profiles/other/config.archived.yaml'}
        cfgs={}
        for n,p in configs.items():
            db=root/(n+'.db');cfg={'publishing':{'channel_id':n,'database_path':str(db)}};cfgs[n]=cfg;p.write_text(yaml.safe_dump(cfg))
            with closing(sqlite3.connect(db)) as con:
                con.executescript('CREATE TABLE publishing_queue(id INTEGER PRIMARY KEY, channel_id TEXT, status TEXT, youtube_video_id TEXT);CREATE TABLE analytics_snapshots(id INTEGER PRIMARY KEY,queue_id INTEGER,observed_at TEXT);')
                con.execute('INSERT INTO publishing_queue VALUES(1,?,?,?)',(n,'uploading','fixture'))
                for age in (30,1): con.execute('INSERT INTO analytics_snapshots(queue_id,observed_at) VALUES(1,?)',((now-timedelta(days=age)).isoformat(),))
                con.commit()
            stamp=(now-timedelta(days=30)).isoformat()
            (root/'data/channel_identity'/f'{n}.json').write_text(json.dumps(dict(binding='b',channel_id='cid',title='old',checked_at=stamp)))
        app=SimpleNamespace(root=root,channel='default')
        assert saved_identity(app,'b','cid')=={}
        assert maintain_profile(root,'other',cfgs['other'],configs,now)=={'analytics_removed':1,'expired_identity_removed':1}
        assert (root/'data/channel_identity/default.json').exists()
        assert audit_profile(root,'other',cfgs['other'],configs)['snapshots']==1
        assert audit_profile(root,'default',cfgs['default'],configs)['snapshots']==2
        assert erase_authorized_analytics(root,'other',cfgs['other'],configs)==1
        info=audit_profile(root,'other',cfgs['other'],configs);assert info['snapshots']==0 and info['remote_id_rows']==1 and info['unresolved_uploads']==1
        bad=dict(cfgs['default'],publishing=dict(cfgs['default']['publishing'],database_path=str(root/'other.db')))
        try: maintain_profile(root,'default',bad,configs)
        except ValueError: pass
        else: raise AssertionError('shared database accepted')
        assert audit_profile(root,'default',cfgs['default'],configs)['snapshots']==2
        assert maintain_profile(root,'other',cfgs['other'],configs,now)=={'analytics_removed':0,'expired_identity_removed':0}
    print('PASS: expired identity hidden, archived cache cleanup, confirmed-revocation cache erasure, shared database refusal, repeat safety and preserved unresolved upload')

if __name__=='__main__':main()
