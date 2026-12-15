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
