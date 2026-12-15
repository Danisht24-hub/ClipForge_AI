"""Offline retention tests; temporary SQLite files, no API or production data."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
from pipeline.api_data_retention import inspect, prune, current
from pipeline.analytics import PerformanceAnalytics
from pipeline.publishing_queue import PublishingQueue


def main():
    with TemporaryDirectory() as temp:
        root=Path(temp); db=root/'publishing.db'
        cfg={'publishing':{'database_path':str(db),'channel_id':'default'}}
        assert prune(cfg)=={'removed':0} and not db.exists()
        q=PublishingQueue(db)
        analytics=PerformanceAnalytics(cfg)
        now=datetime.now(timezone.utc)
        rows=[]
        for name in ['default','other']:
            file=root/(name+'.mp4');file.write_bytes(name.encode())
            q.add_clip({'video_path':str(file),'clip_id':name,'title':'fixture'},channel_id=name)
        with q.connect() as c:
            ids=dict((row['channel_id'],row['id']) for row in c.execute('SELECT id,channel_id FROM publishing_queue'))
            for k,i in ids.items():
                c.execute('UPDATE publishing_queue SET youtube_video_id=?,status=? WHERE id=?',('fixture_'+k,'uploaded',i))
            for stamp in [(now-timedelta(days=31)).isoformat(), (now-timedelta(days=29)).isoformat(), 'bad timestamp', (now-timedelta(hours=1)).isoformat(), (now-timedelta(hours=2)).isoformat()]:
                c.execute('INSERT INTO analytics_snapshots(queue_id,video_id,observed_at,views) VALUES(?,?,?,?)',(ids['default'],'fixture_default',stamp,42))
            c.execute('INSERT INTO analytics_snapshots(queue_id,video_id,observed_at,views) VALUES(?,?,?,?)',(ids['other'],'fixture_other',(now-timedelta(days=31)).isoformat(),17))
            c.execute('INSERT INTO analytics_snapshots(queue_id,video_id,observed_at,views) VALUES(?,?,?,?)',(999,'orphan','bad',7))
        assert inspect(cfg,now)=={'snapshots':5,'expired_or_invalid':3,'unassigned':1}
        out=analytics.report();assert len(out)==1 and out[0]['views']==42 and 'view_delta' not in out[0] and 'interaction_rate' not in out[0]
        assert analytics.report(dict(cfg,privacy_consent_required=True))==[]
        assert prune(cfg,now)=={'removed':3}
        assert prune(cfg,now)=={'removed':0}
        assert inspect(cfg,now)=={'snapshots':2,'expired_or_invalid':0,'unassigned':1}
        with q.connect() as c:
            assert c.execute('SELECT COUNT(*) FROM publishing_queue').fetchone()[0]==2
            assert c.execute('SELECT COUNT(*) FROM analytics_snapshots WHERE queue_id=?',(ids['other'],)).fetchone()[0]==1
            assert c.execute('SELECT COUNT(*) FROM analytics_snapshots WHERE queue_id=999').fetchone()[0]==1
        assert not current('2026-12-01T00:00:00',now)
        print('PASS: read-only inspection, boundary and malformed timestamps, raw counters, consent display restriction, profile isolation, idempotent expiry, no queue deletion')

if __name__=='__main__':main()
