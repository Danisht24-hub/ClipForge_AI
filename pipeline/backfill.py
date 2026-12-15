"""Explicit, bounded promotion of known historical videos into the normal queue."""
from datetime import datetime, timedelta, timezone
import re

MARKER = 'historical_backfill'


def publication_time(value):
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (AttributeError, TypeError, ValueError):
        return None


def promote(config, registry, queue, source, limit=5, days=None, discovery=None, now=None, include_unregistered=False):
    """Called with automation locks held. No downloads or uploads here.

    Revalidate candidates against fresh channel discovery, then atomically promote
    only baseline rows. Existing job history is never reset or duplicated.
    """
    from pipeline.local_source_policy import require_remote
    require_remote(config)
    from pipeline.source_monitor import SourceMonitor
    from pipeline.youtube_discovery import YouTubeDiscoveryEngine
    from pipeline.lifecycle import admission
    source.validate()
    if not source.enabled or not source.reuse_authorized or not source.channel_id:
        raise ValueError('Backfill requires an enabled, authorized source with a channel ID.')
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError('Backfill limit must be 1–10 videos.')
    if days is not None and (type(days) is not int or not 1 <= days <= 7):
        raise ValueError('Date window must be 1–7 days.')
    stored = registry.get_source(source.id)
    if not stored or not stored['initialized'] or stored['channel_id'] != source.channel_id:
        raise ValueError('Run normal source monitoring first and verify the source identity.')
    allowed, reason = admission(config)
    if not allowed:
        raise ValueError(reason)
    settings = config.get('source_monitor', {})
    flags = dict(discover_videos=settings.get('discover_videos', True),
                 discover_shorts=settings.get('discover_shorts', False),
                 discover_livestreams=settings.get('discover_livestreams', False))
    if not any(flags.values()):
        raise ValueError('All discovery types are disabled.')
    engine = discovery or YouTubeDiscoveryEngine(max_videos=min(50, max(limit, settings.get('max_videos_per_source', 15))), request_timeout=settings.get('request_timeout_seconds',30))
    monitor = SourceMonitor(registry, engine, **flags)
    videos = engine.discover(source, **flags)
    if any(v.channel_id and v.channel_id != source.channel_id for v in videos):
        raise ValueError('Discovery returned a different channel identity.')
    now = now or datetime.now(timezone.utc)
    candidates = []
    for v in videos:
        if (v.source_id != source.id or v.channel_id != source.channel_id or v.platform != source.platform
                or not re.fullmatch(r'[A-Za-z0-9_-]{11}', v.video_id)):
            continue
        # Flat discovery sometimes lacks availability; the normal executor must verify it again.
        eligible, _ = monitor.evaluate_video(source, v)
        if not eligible:
            continue
        old = registry.get_video(v.video_id, v.platform)
        if old is None and include_unregistered:
            # Expanded historical scan: register only fresh, identity-checked candidates.
            registry.register_video(source.id,v.video_id,v.video_url,platform=v.platform,title=v.title,duration_seconds=v.duration_seconds,published_at=v.published_at,status='baseline')
            old=registry.get_video(v.video_id,v.platform)
        if not old or old['source_id'] != source.id or old['status'] != 'baseline':
            continue
        if queue.get_job_by_video(v.video_id, v.platform) is not None:
            continue
        date = publication_time(v.published_at or old.get('published_at'))
        if date is not None and date > now:
            continue
        if days is not None and (date is None or date < now - timedelta(days=days)):
            continue
        candidates.append((date or datetime.min.replace(tzinfo=timezone.utc), old['id'], v))
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    promoted = []
    with registry._connect() as con:
        con.execute('BEGIN IMMEDIATE')
        for _, _, v in candidates:
            if len(promoted) >= limit:
                break
            cur = con.execute('''UPDATE discovered_videos SET status='discovered', error_message=?,
                duration_seconds=?, updated_at=? WHERE source_id=? AND platform=? AND video_id=? AND status='baseline' ''',
                (MARKER, v.duration_seconds, registry._now(), source.id, v.platform, v.video_id))
            if cur.rowcount:
                promoted.append(v.video_id)
    return promoted
