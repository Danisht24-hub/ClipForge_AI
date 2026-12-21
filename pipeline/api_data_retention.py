"""Bounded retention for YouTube analytics snapshots only.

Never removes publishing queue, upload recovery, source registry, or media.
This is a deliberately narrow first step, not full API-data erasure.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

RETENTION_DAYS = 29  # One-day safety margin for the hourly maintenance task.


def current(stamp, now):
    try:
        at = datetime.fromisoformat(stamp)
        return (at.utcoffset() is not None and
                now - timedelta(days=RETENTION_DAYS) < at <= now + timedelta(minutes=1))
    except (ValueError, TypeError, OverflowError):
        return False


def snapshot_rows(db, channel):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='analytics_snapshots'").fetchone()
    if not exists:
        return []
    return db.execute('''SELECT a.id,a.observed_at FROM analytics_snapshots a
        JOIN publishing_queue q ON q.id=a.queue_id WHERE q.channel_id=?''', (channel,)).fetchall()


def inspect(config, now=None):
    now = now or datetime.now(timezone.utc)
    pub = config.get('publishing', {})
    path = Path(pub.get('database_path', 'database/publishing_queue.db')).resolve()
    if not path.is_file():
        return {'snapshots': 0, 'expired_or_invalid': 0, 'unassigned': 0}
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=5)) as db:
        db.execute('PRAGMA query_only=ON')
        rows = snapshot_rows(db, pub.get('channel_id','default'))
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='analytics_snapshots'").fetchone()
        orphan = db.execute('''SELECT COUNT(*) FROM analytics_snapshots a LEFT JOIN publishing_queue q
            ON a.queue_id=q.id WHERE q.id IS NULL''').fetchone()[0] if exists else 0
    return {'snapshots': len(rows), 'expired_or_invalid': sum(not current(stamp, now) for _,stamp in rows), 'unassigned': orphan}


def prune(config, now=None, *, all_snapshots=False):
    """Delete expired/malformed analytics only; hold a SQLite write transaction.

    No API calls; no database created; never touches other profiles' rows.
    SQLite secure_delete is best effort, not guaranteed physical erasure.
    """
    now = now or datetime.now(timezone.utc)
    pub = config.get('publishing', {})
    path = Path(pub.get('database_path', 'database/publishing_queue.db')).resolve()
    if not path.is_file():
        return {'removed': 0}
    with closing(sqlite3.connect(path.as_uri()+'?mode=rw', uri=True, timeout=5)) as db:
        db.execute('PRAGMA secure_delete=ON')
        db.execute('BEGIN IMMEDIATE')
        try:
            rows = snapshot_rows(db, pub.get('channel_id','default'))
            expired = [(i,) for i,stamp in rows if all_snapshots or not current(stamp, now)]
            if expired:
                db.executemany('DELETE FROM analytics_snapshots WHERE id=?', expired)
            db.commit()
        except Exception:
            db.rollback()
            raise
    return {'removed': len(expired)}


def expire_settled_public_uploads(root, config, now=None):
    """Minimize old settled-upload API metadata in a restricted local-file profile.

    Caller MUST hold that profile's publishing-worker lock. No network calls,
    no source media deletion, and no remote video mutations. Ambiguous/active
    records remain untouched and impose a publishing hold for manual review.
    This is deliberately not full revocation or all-store API data erasure.
    """
    from pipeline.release_guard import restricted
    if config.get('source_acquisition') != 'local_only' or not restricted(root):
        return {'applicable': False, 'expired': 0, 'held': 0}
    from pipeline.channel_lifecycle import configurations, read_config
    from pipeline.compliance_maintenance import checked_db
    from pipeline.local_source_policy import valid
    import json
    root = Path(root).resolve()
    channel = config.get('publishing', {}).get('channel_id', 'default')
    configs = configurations(root)
    if channel not in configs:
        raise ValueError('No registered profile for metadata maintenance')
    saved = read_config(configs[channel])
    path = checked_db(root, channel, config, configs)
    if (saved.get('source_acquisition') != 'local_only'
            or checked_db(root, channel, saved, configs) != path
            or saved.get('youtube', {}).get('expected_channel_id') != config.get('youtube', {}).get('expected_channel_id')):
        raise ValueError('Saved profile differs from running configuration; expiry refused')
    now = now or datetime.now(timezone.utc)
    if not path.is_file():
        return {'applicable': True, 'expired': 0, 'held': 0}
    def parse(stamp):
        try:
            t = datetime.fromisoformat(stamp)
            return t if t.utcoffset() is not None else None
        except (TypeError, ValueError, AttributeError):
            return None
    expired = held = 0
    with closing(sqlite3.connect(path.as_uri()+'?mode=rw', uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA secure_delete=ON')
        db.execute('BEGIN IMMEDIATE')
        try:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'publishing_queue' not in tables:
                raise ValueError('Publishing queue schema unavailable')
            if db.execute("SELECT 1 FROM publishing_queue WHERE channel_id IS NULL OR channel_id<>? LIMIT 1", (channel,)).fetchone():
                raise ValueError('Mixed-owner publishing queue; expiry refused')
            db.execute('''CREATE TABLE IF NOT EXISTS api_metadata_expirations (
                queue_id INTEGER PRIMARY KEY, expired_at TEXT NOT NULL
            )''')
            if 'upload_recovery' not in tables:
                held = db.execute("""SELECT COUNT(*) FROM publishing_queue
                    WHERE COALESCE(youtube_video_id,'')<>'' OR COALESCE(youtube_url,'')<>''""").fetchone()[0]
                db.commit()
                return {'applicable': True, 'expired': 0, 'held': held}
            held += db.execute('''SELECT COUNT(*) FROM upload_recovery r LEFT JOIN publishing_queue q
                ON q.id=r.queue_id WHERE q.id IS NULL''').fetchone()[0]
            # Do not erase an unknown session, unconfirmed future schedule, unexpected
            # visibility or ambiguous upload: a retry might create a duplicate.
            rows = db.execute('''SELECT q.id,q.status,q.video_hash,q.source_url,q.youtube_video_id AS qvid,
                q.youtube_url,q.updated_at AS queue_updated,r.state,r.youtube_video_id AS rvid,
                r.session_uri,r.destination_channel_id,r.created_at,r.completed_at,r.publish_at,
                r.schedule_confirmed,r.visibility_hold
                FROM publishing_queue q LEFT JOIN upload_recovery r ON r.queue_id=q.id
                WHERE COALESCE(q.youtube_video_id,'')<>'' OR COALESCE(q.youtube_url,'')<>''
                   OR COALESCE(r.youtube_video_id,'')<>'' OR COALESCE(r.session_uri,'')<>''
                   OR COALESCE(r.destination_channel_id,'')<>''
                ''').fetchall()
            for r in rows:
                # A local edit timestamp is not a data refresh. Completion is the
                # original receipt timestamp; newer remote analytics do not extend it.
                stamp = r['completed_at'] if r['state']=='completed' else r['created_at']
                if current(stamp, now):
                    continue
                # Only local provenance, matching completed receipt and past
                # confirmed schedule can be sanitized without relaxing upload gates.
                receipt = db.execute('SELECT * FROM local_source_receipts WHERE queue_id=?',(r['id'],)).fetchone() if 'local_source_receipts' in tables else None
                try:
                    local = bool(receipt and receipt['channel_id']==channel and receipt['clip_hash']==r['video_hash'] and valid(json.loads(receipt['source_receipt'])))
                except (ValueError, TypeError, KeyError, IndexError):
                    local = False
                done = parse(r['completed_at'])
                at = parse(r['publish_at']) if r['publish_at'] else None
                expected = config.get('youtube', {}).get('expected_channel_id')
                safe = (local and not r['source_url'] and r['status'] in ('uploaded','published')
                        and r['state']=='completed' and done is not None and done<=now-timedelta(days=RETENTION_DAYS)
                        and bool(r['qvid']) and r['qvid']==r['rvid']
                        and r['youtube_url'] in (None,'','https://www.youtube.com/watch?v='+r['qvid'])
                        and bool(expected) and r['destination_channel_id']==expected
                        and not r['session_uri'] and not r['visibility_hold']
                        and (not r['publish_at'] or (at is not None and at<=now and r['schedule_confirmed']==1)))
                if 'playlist_assignments' in tables and db.execute('SELECT 1 FROM playlist_assignments WHERE queue_id=?',(r['id'],)).fetchone():
                    safe = False
                if not safe:
                    held += 1
                    continue
                if 'analytics_snapshots' in tables:
                    db.execute('DELETE FROM analytics_snapshots WHERE queue_id=?',(r['id'],))
                db.execute('''UPDATE publishing_queue
                    SET youtube_video_id=NULL,youtube_url=NULL,published_at=NULL,error_message=NULL
                    WHERE id=?''',(r['id'],))
                db.execute('''UPDATE upload_recovery SET youtube_video_id=NULL,session_uri=NULL,
                    destination_channel_id=NULL,publish_at=NULL,schedule_confirmed=0,last_error=NULL
                    WHERE queue_id=?''',(r['id'],))
                db.execute('INSERT OR REPLACE INTO api_metadata_expirations(queue_id,expired_at) VALUES (?,?)',
                           (r['id'],now.isoformat()))
                expired += 1
            db.commit()
        except Exception:
            db.rollback()
            raise
    # SQLite secure_delete affects logical pages; WAL, log and backup cleanup
    # are separate production release gates. No physical erasure claim.
    return {'applicable': True, 'expired': expired, 'held': held}
