"""Read-only YouTube Data API counters, stored as historical snapshots."""
from datetime import datetime, timedelta, timezone
from pipeline.publishing_queue import PublishingQueue
from pipeline.application_lock import ApplicationLock


class PerformanceAnalytics:
    def __init__(self, config):
        self.config=config
        pub=config.get('publishing',{})
        self.lock_path=pub.get("worker_lock","database/publishing_worker.lock")
        self.channel=pub.get('channel_id','default')
        self.expected=config.get('youtube',{}).get('expected_channel_id')
        self.queue=PublishingQueue(pub.get('database_path','database/publishing_queue.db'))
        with self.queue.connect() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS analytics_snapshots (
                id INTEGER PRIMARY KEY, queue_id INTEGER NOT NULL, video_id TEXT NOT NULL,
                observed_at TEXT NOT NULL, views INTEGER, likes INTEGER, comments INTEGER,
                privacy TEXT, UNIQUE(queue_id, observed_at))''')
            c.execute('CREATE INDEX IF NOT EXISTS idx_analytics_latest ON analytics_snapshots(queue_id,id DESC)')

    @staticmethod
    def counter(item,key):
        try:
            val=int(item[key]); return val if val>=0 else None
        except (KeyError,ValueError,TypeError): return None

    def fetch(self, youtube=None):
        # Share the upload worker lock so a token refresh cannot race a publishing attempt.
        with ApplicationLock(self.lock_path):
            return self._fetch_locked(youtube)

    def _fetch_locked(self, youtube=None):
        if not self.expected: raise ValueError('Configure the expected destination channel first.')
        if youtube is None:
            from pipeline.youtube_uploader import YouTubeUploader
            uploader=YouTubeUploader(self.config['youtube']); uploader.connect(); youtube=uploader.youtube
        else:
            # Dependency injection for offline tests; still verify identity.
            channels=youtube.channels().list(part='id',mine=True).execute().get('items',[])
            if self.expected not in {item['id'] for item in channels}:
                raise ValueError('Authenticated channel mismatch')
        clips=[c for c in self.queue.get_clips() if c['channel_id']==self.channel and c['status'] in ('uploaded','published') and c.get('youtube_video_id')]
        total=0; missing=0
        now=datetime.now(timezone.utc)
        for start in range(0,len(clips),50):
            group=clips[start:start+50]; ids={c['youtube_video_id']:c for c in group}
            response=youtube.videos().list(part='snippet,statistics,status',id=','.join(ids)).execute()
            seen=set()
            with self.queue.connect() as c:
                # Serialize timestamp allocation and insertion, even if another
                # database writer does not use the publishing worker lock.
                c.execute('BEGIN IMMEDIATE')
                for item in response.get('items',[]):
                    vid=item.get('id')
                    if vid not in ids or vid in seen or item.get('snippet',{}).get('channelId')!=self.expected: continue
                    stats=item.get('statistics',{}); clip=ids[vid]; seen.add(vid)
                    # Fast polls can share a clock tick. Preserve every snapshot
                    # and its counters, allocating the next unused microsecond
                    # for this queue item only when the timestamp collides.
                    observed=now
                    while c.execute('SELECT 1 FROM analytics_snapshots WHERE queue_id=? AND observed_at=?',(clip['id'],observed.isoformat())).fetchone():
                        observed+=timedelta(microseconds=1)
                    c.execute('INSERT INTO analytics_snapshots(queue_id,video_id,observed_at,views,likes,comments,privacy) VALUES (?,?,?,?,?,?,?)',(clip['id'],vid,observed.isoformat(),self.counter(stats,'viewCount'),self.counter(stats,'likeCount'),self.counter(stats,'commentCount'),item.get('status',{}).get('privacyStatus')))
                    total+=1
            missing+=len(ids)-len(seen)
        return {'observed':total,'missing_or_wrong_channel':missing}

    def report(self):
        with self.queue.connect() as c:
            rows=c.execute('''SELECT a.*,q.title,q.category,q.highlight_score FROM analytics_snapshots a
                JOIN publishing_queue q ON q.id=a.queue_id AND q.youtube_video_id=a.video_id
                WHERE q.channel_id=? AND a.id=(SELECT MAX(id) FROM analytics_snapshots b WHERE b.queue_id=a.queue_id AND b.video_id=a.video_id)
                ORDER BY a.id DESC''',(self.channel,)).fetchall()
            out=[]
            for row in rows:
                item=dict(row); prev=c.execute('SELECT views,observed_at FROM analytics_snapshots WHERE queue_id=? AND video_id=? AND id<? ORDER BY id DESC LIMIT 1',(item['queue_id'],item['video_id'],item['id'])).fetchone()
                item['view_delta']=item['views']-prev['views'] if prev and item['views'] is not None and prev['views'] is not None else None
                item['previous_observed_at']=prev['observed_at'] if prev else None
                item['interaction_rate']=round(100*(item['likes']+item['comments'])/item['views'],2) if item['views'] and item['likes'] is not None and item['comments'] is not None else None
                out.append(item)
        return out
