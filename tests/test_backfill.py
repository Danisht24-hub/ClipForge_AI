"""Offline historical backfill: fresh discovery fixture and real SQLite queues."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from pipeline.backfill import promote, MARKER
from pipeline.source_config import SourceConfig
from pipeline.source_registry import SourceRegistry
from pipeline.processing_queue import ProcessingQueue
from pipeline.processing_scheduler import ProcessingScheduler
from pipeline.youtube_discovery import DiscoveredVideo

CID='UC'+'a'*22
NOW=datetime(2026,12,3,12,tzinfo=timezone.utc)

class Discovery:
    def __init__(self, videos): self.videos=videos
    def discover(self, source, **flags): return self.videos

class Manager:
    def __init__(self, source): self.source=source
    def load(self): return [self.source]

def rejects(fn):
    try: fn()
    except ValueError: return
    raise AssertionError('Expected refusal')

def main():
    with TemporaryDirectory() as tmp:
        root=Path(tmp); r=SourceRegistry(root/'source.db'); q=ProcessingQueue(root/'queue.db')
        src=SourceConfig('fixture','Fixture',channel_id=CID,enabled=True,reuse_authorized=True,detector='v3')
        r.register_source(src.id,src.name,src.platform,CID); r.mark_initialized(src.id)
        config={'processing':{'enabled':True,'auto_enqueue':True},'source_monitor':{'discover_videos':True},'lifecycle':{'protect':False}}
        def video(n,age,**kw):
            vid=str(n).zfill(11); date=(NOW-timedelta(days=age)).isoformat()
            v=DiscoveredVideo(src.id,vid,'Fixture '+str(n),'https://www.youtube.com/watch?v='+vid,channel_id=CID,duration_seconds=180,published_at=date,availability='public',**kw)
            r.register_video(src.id,vid,v.video_url,duration_seconds=v.duration_seconds,published_at=date,status='baseline'); return v
        a,b,c,d=video(1,1),video(2,2),video(3,9),video(4,1,is_live=True)
        old=video(5,1); q.add_job(src.id,old.video_id,old.video_url,reuse_authorized=True)
        skipped=video(6,1); r.update_video_status(skipped.video_id,'skipped')
        engine=Discovery([c,b,a,d,old,skipped])
        rejects(lambda:promote(config,r,q,replace(src,reuse_authorized=False),discovery=engine,now=NOW))
        rejects(lambda:promote(config,r,q,src,limit=11,discovery=engine,now=NOW))
        rejects(lambda:promote(config,r,q,src,discovery=Discovery([replace(a,channel_id='UC'+'b'*22)]),now=NOW))
        assert promote(config,r,q,src,limit=1,days=7,discovery=engine,now=NOW)==[a.video_id]
        assert r.get_video(a.video_id)['error_message']==MARKER
        assert promote(config,r,q,src,days=7,discovery=engine,now=NOW)==[b.video_id]
        assert promote(config,r,q,src,days=7,discovery=engine,now=NOW)==[]
        assert promote(config,r,q,src,discovery=engine,now=NOW)==[c.video_id]
        assert r.get_video(d.video_id)['status']=='baseline' and r.get_video(old.video_id)['status']=='baseline'
        fresh=video(7,0); r.update_video_status(fresh.video_id,'discovered')
        scheduler=ProcessingScheduler(config,registry=r,queue=q,config_manager=Manager(src))
        assert scheduler.run_once().enqueued==4
        assert scheduler.run_once().enqueued==0
        assert q.get_job_by_video(fresh.video_id,'youtube')['priority']>q.get_job_by_video(a.video_id,'youtube')['priority']
        assert not q.get_job_by_video(a.video_id,'youtube')['metadata_verified']
        assert r.get_video(a.video_id)['status']=='queued'
        print('PASS: bounded newest-first backfill, date filter, authorization, channel identity, live exclusion, existing-job protection, idempotency and lower queue priority')

if __name__=='__main__': main()
