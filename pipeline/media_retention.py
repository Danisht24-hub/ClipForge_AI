"""Conservative, local-only retention for terminal automatic processing attempts.
Never removes active/retry checkpoints, review media, manual assets, or remote videos.
Called while the profile publishing lock is held; additional shared processing lock
protects the attempt tree from a new executor. SQLite rows and sidecars stay intact.
"""
import logging
import json
from datetime import datetime, timezone
import re
import time
from pathlib import Path
from pipeline.lifecycle import is_media, scoped_file, walk_files

LOG = logging.getLogger(__name__)


def _under(path, root):
    try:
        return Path(path).absolute().is_relative_to(root)
    except (TypeError, ValueError):
        return False


def _safe_attempt(work, root):
    return (work.is_dir() and work.resolve() == work and work.is_relative_to(root)
            and re.fullmatch(r'job_\d+', work.parent.name)
            and re.fullmatch(r'attempt_[A-Za-z0-9_-]+', work.name))


def _remember_source(cleaner, work, path):
    """Durable exact source hash before deleting successful source media."""
    if path.suffix.lower() not in {'.mp4','.mkv','.webm','.mov','.avi','.m4v'}:
        return
    digest = cleaner.queue.calculate_hash(path)
    with cleaner.queue.connect() as con:
        con.execute('CREATE TABLE IF NOT EXISTS retired_source_media (path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, bytes INTEGER NOT NULL, retired_at TEXT NOT NULL)')
        con.execute('INSERT OR REPLACE INTO retired_source_media VALUES (?,?,?,?)', (str(path), digest, path.stat().st_size, datetime.now(timezone.utc).isoformat()))


def _remove_media(work, directories, protected, min_age=0, cleaner=None):
    removed = size = 0
    for directory in directories:
        for path in walk_files(work / directory):
            if not is_media(path) or path in protected or not scoped_file(path, work):
                continue
            try:
                stat = path.stat()
                if time.time() - stat.st_mtime < min_age:
                    continue
                if cleaner is not None and directory == 'raw':
                    _remember_source(cleaner, work, path)
                path.unlink()
                removed += 1
                # Hardlinked data only frees physical bytes on last unlink.
                if stat.st_nlink <= 1:
                    size += stat.st_size
            except OSError:
                continue
    return removed, size


def prune_terminal_attempts(cleaner, grace_seconds=900, *, processing_lock=None):
    """Clean obsolete/failed attempts, and sources with settled handoff outcomes.

    Unregistered output media is removed only in abandoned attempts (never the
    successful report). Rejected output remains available for review/regeneration.
    Source files of the successful attempt are retained if ANY associated clip
    is pending, approved, uploading, failed, or has an unverified remote upload.
    """
    from pipeline.processing_queue import ProcessingQueue
    from pipeline.application_lock import ApplicationLock
    from pipeline.lifecycle import settings
    if not settings(cleaner.config)['cleanup']:
        return 0, 0
    lock_path = Path(__file__).resolve().parents[1] / 'data' / 'shared_processing.lock'
    owns_lock = processing_lock is None
    lock = ApplicationLock(lock_path) if owns_lock else processing_lock
    if owns_lock:
        if not lock.acquire():
            return 0, 0
    elif not isinstance(lock, ApplicationLock) or lock.handle is None or lock.lock_path.resolve() != lock_path.resolve():
        raise ValueError('Retention requires the acquired shared processing lock')
    try:
        queue = cleaner.queue
        jobs = ProcessingQueue(cleaner.config.get('processing', {}).get('database_path', 'database/processing_queue.db'))
        with jobs._connect() as con:
            rows = [jobs._decode_job(r) for r in con.execute("SELECT * FROM processing_jobs WHERE status IN ('completed','failed','cancelled','pending','retry_wait')")]
            has_table = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='publishing_handoffs'").fetchone()
            handed = {r[0] for r in con.execute("SELECT job_id FROM publishing_handoffs WHERE status='completed'")} if has_table else set()
        # Handoff commits its publishing rows before recording completion. Read
        # the queue AFTER the handoff snapshot so a concurrent completed handoff
        # cannot be mistaken for a source with zero related review clips.
        clips = queue.get_clips()
        recovery = {r['queue_id']: r for r in cleaner.recovery.get_states()}
        with queue.connect() as con:
            clean = {r[0] for r in con.execute('SELECT queue_id FROM media_cleanup WHERE video_removed=1 AND archive_removed=1')}
        protected = {Path(c['video_path']).absolute() for c in clips}
        protected.update(Path(r['stored_path']).absolute() for r in recovery.values() if r.get('stored_path'))
        removed = total = 0
        for job in rows:
            job_dir = cleaner.workspace / f"job_{job['id']}"
            if not job_dir.is_dir() or job_dir.resolve() != job_dir:
                continue
            result = job.get('result') or {}
            winner = Path(result.get('workspace') or '.').absolute()
            # For completed jobs, require successful handoff before touching any attempt.
            if job['status'] == 'completed' and (job['id'] not in handed or not _safe_attempt(winner, cleaner.workspace) or winner.parent != job_dir):
                continue
            urls={job.get('video_url')} | {c.get('source_url') for c in clips if _under(c['video_path'],job_dir)}
            urls.discard(None); urls.discard('')
            related = [c for c in clips if _under(c['video_path'], job_dir) or c.get('source_url') in urls]
            def settled(c):
                if c['status'] in ('uploaded', 'published'):
                    return c['id'] in clean
                if c['status'] == 'rejected':
                    return not c.get('youtube_video_id') and not c.get('attempts') and c['id'] not in recovery
                return False
            for work in job_dir.glob('attempt_*'):
                if not _safe_attempt(work, cleaner.workspace):
                    continue
                # Obsolete attempts or terminal failures have no future executor
                # unless explicitly retried; retain all queue-referenced attempts.
                if work != winner:
                    if any(_under(p, work) for p in protected):
                        continue
                    if job['status'] in ('pending', 'retry_wait'):
                        # Only clean uncheckpointed partial data; a completed download
                        # and its transcript evidence remain available to retry.
                        # A killed merge may be complete but not checkpointed.
                        # Recover before the legacy partial-attempt cleanup can erase it.
                        from pipeline.merge_recovery import recover_attempt
                        recovery_status = recover_attempt(work,job['video_id'],cleanup=True,config=cleaner.config) if job.get('reuse_authorized') else 'none'
                        if recovery_status == 'waiting' or (work/'source_checkpoint.json').exists():
                            n, b = _remove_media(work, ('audio','clips'), protected, grace_seconds)
                        else:
                            n, b = _remove_media(work, ('raw','audio','clips'), protected, grace_seconds)
                    else:
                        n, b = _remove_media(work, ('raw','audio','clips'), protected, grace_seconds)
                elif job['status'] == 'completed' and all(settled(c) for c in related):
                    # Handoff completed means every report item was either queued,
                    # deduplicated or dropped by the handoff quality policy. Retain
                    # unregistered/rejected renders and all non-media evidence.
                    n, b = _remove_media(work, ('raw','audio'), protected, cleaner=cleaner)
                elif job['status'] == 'completed':
                    # The source and transcript remain available for regeneration;
                    # extracted PCM is only a reproducible intermediate.
                    report=result.get('report') or {}
                    raw=Path(report.get('input_video') or '.').absolute()
                    if scoped_file(raw,work) and raw.is_relative_to(work/'raw') and (work/'transcripts'/(raw.stem+'.json')).is_file():
                        n,b=_remove_media(work,('audio',),protected,grace_seconds)
                    else: continue
                else:
                    continue
                removed += n; total += b
        if removed:
            LOG.info('Terminal attempt retention: removed %s media files, reclaimed at least %.2f MiB', removed, total / 1024**2)
        return removed, total
    finally:
        if owns_lock:
            lock.release()


def prune_before_processing(config, config_path, processing_lock, *, grace_seconds=900):
    """Run existing local retention at a safe pre-claim boundary.

    The caller holds the shared processing lock. The publishing lock is
    acquired non-blocking: publishers take the locks in the opposite order,
    so never wait for them here. Return None if maintenance was deferred or
    disabled, otherwise (removed files, physical bytes reclaimed).
    No uploader or YouTube connection is created.
    """
    import yaml
    from pipeline.application_lock import ApplicationLock
    from pipeline.lifecycle import Cleanup, settings
    from pipeline.publishing_queue import PublishingQueue
    from pipeline.upload_recovery import UploadRecoveryManager
    if not settings(config)['cleanup']:
        return None
    try:
        live = yaml.safe_load(Path(config_path).read_text(encoding='utf-8-sig'))
        if not settings(live)['cleanup']:
            return None
        for section, keys in (
            ('processing', ('database_path', 'workspace_directory')),
            ('publishing', ('database_path', 'storage_directory', 'channel_id', 'worker_lock')),
            ('youtube', ('expected_channel_id',)),
        ):
            if any(live.get(section, {}).get(k) != config.get(section, {}).get(k) for k in keys):
                return None
    except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError):
        return None
    pub = config.get('publishing', {})
    db = Path(pub.get('database_path', 'database/publishing_queue.db'))
    if not db.is_file():
        return None
    lock = ApplicationLock(pub.get('worker_lock', 'database/publishing_worker.lock'))
    if not lock.acquire():
        LOG.info('Pre-processing retention deferred: publishing lock busy')
        return None
    try:
        queue = PublishingQueue(db)
        recovery = UploadRecoveryManager(db)
        return prune_terminal_attempts(Cleanup(config, queue, recovery), grace_seconds,
                                       processing_lock=processing_lock)
    finally:
        lock.release()
