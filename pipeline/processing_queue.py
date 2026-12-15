import json
import sqlite3
import uuid

from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta


class ProcessingQueue:

    VALID_STATUSES = {
        "pending",
        "running",
        "completed",
        "retry_wait",
        "failed",
        "cancelled",
    }

    VALID_DETECTORS = {"v1", "v2", "v3"}

    VALID_CATEGORIES = {
        "general",
        "gaming",
        "podcast",
        "educational",
        "interview",
        "comedy",
        "motivation",
        "irl",
    }

    def __init__(
        self,
        database_path="database/processing_queue.db",
        clock=None
    ):

        self.database_path = Path(database_path)

        self.database_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        self.clock = clock or (
            lambda: datetime.now(timezone.utc)
        )

        self._initialize_database()

    # ==========================================
    # DATABASE CONNECTION
    # ==========================================

    def _now(self):

        return self.clock().isoformat()

    @contextmanager
    def _connect(self):

        connection = sqlite3.connect(
            str(self.database_path),
            timeout=30
        )

        connection.row_factory = sqlite3.Row

        try:

            connection.execute(
                "PRAGMA foreign_keys = ON"
            )

            connection.execute(
                "PRAGMA busy_timeout = 30000"
            )

            yield connection

            connection.commit()

        except Exception:

            connection.rollback()

            raise

        finally:

            connection.close()

    # ==========================================
    # DATABASE INITIALIZATION
    # ==========================================

    def _initialize_database(self):

        with self._connect() as connection:

            connection.execute(
                "PRAGMA journal_mode = WAL"
            )

            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS processing_jobs (

                    id INTEGER PRIMARY KEY AUTOINCREMENT,

                    source_id TEXT NOT NULL,

                    platform TEXT NOT NULL,

                    video_id TEXT NOT NULL,

                    video_url TEXT NOT NULL,

                    title TEXT,

                    channel_name TEXT,

                    category TEXT NOT NULL,

                    detector TEXT NOT NULL,

                    max_clips INTEGER NOT NULL,

                    priority INTEGER NOT NULL DEFAULT 100,

                    status TEXT NOT NULL DEFAULT 'pending',

                    attempts INTEGER NOT NULL DEFAULT 0,

                    max_attempts INTEGER NOT NULL DEFAULT 3,

                    reuse_authorized INTEGER NOT NULL DEFAULT 0,

                    metadata_verified INTEGER NOT NULL DEFAULT 0,

                    source_credit TEXT,

                    worker_id TEXT,

                    claim_token TEXT,

                    heartbeat_at TEXT,

                    next_attempt_at TEXT,

                    started_at TEXT,

                    completed_at TEXT,

                    created_at TEXT NOT NULL,

                    updated_at TEXT NOT NULL,

                    error_message TEXT,

                    result_json TEXT,

                    UNIQUE(platform, video_id),

                    CHECK (
                        status IN (
                            'pending',
                            'running',
                            'completed',
                            'retry_wait',
                            'failed',
                            'cancelled'
                        )
                    ),

                    CHECK(attempts >= 0),

                    CHECK(max_attempts >= 1),

                    CHECK(max_clips >= 1)

                );

                CREATE INDEX IF NOT EXISTS
                    idx_processing_status

                ON processing_jobs(status);

                CREATE INDEX IF NOT EXISTS
                    idx_processing_priority

                ON processing_jobs(
                    status,
                    priority,
                    created_at
                );

                CREATE INDEX IF NOT EXISTS
                    idx_processing_source

                ON processing_jobs(source_id);

                CREATE INDEX IF NOT EXISTS
                    idx_processing_next_attempt

                ON processing_jobs(next_attempt_at);

                CREATE INDEX IF NOT EXISTS
                    idx_processing_heartbeat

                ON processing_jobs(heartbeat_at);
                """
            )

            # Compatibility with the earlier Phase 19 schema.

            columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(processing_jobs)"
                )
            }

            if "claim_token" not in columns:

                connection.execute(
                    """
                    ALTER TABLE processing_jobs
                    ADD COLUMN claim_token TEXT
                    """
                )

    # ==========================================
    # JOB VALIDATION AND CREATION
    # ==========================================

    def add_job(
        self,
        source_id,
        video_id,
        video_url,
        platform="youtube",
        title=None,
        channel_name=None,
        category="general",
        detector="v1",
        max_clips=5,
        priority=100,
        max_attempts=3,
        reuse_authorized=False,
        metadata_verified=False,
        source_credit=None
    ):

        for name, value in (
            ("source_id", source_id),
            ("platform", platform),
            ("video_id", video_id),
            ("video_url", video_url)
        ):

            if (
                not isinstance(value, str)
                or not value.strip()
            ):

                raise ValueError(
                    f"{name} cannot be empty."
                )

        if platform != "youtube":

            raise ValueError(
                "Unsupported source platform."
            )

        if category not in self.VALID_CATEGORIES:

            raise ValueError(
                f"Invalid category: {category}"
            )

        if detector not in self.VALID_DETECTORS:

            raise ValueError(
                f"Invalid detector: {detector}"
            )

        for name, value in (
            ("max_clips", max_clips),
            ("max_attempts", max_attempts)
        ):

            if type(value) is not int or value < 1:

                raise ValueError(
                    f"{name} must be a positive integer."
                )

        if type(priority) is not int:

            raise ValueError(
                "Priority must be an integer."
            )

        if type(reuse_authorized) is not bool:

            raise ValueError(
                "reuse_authorized must be boolean."
            )

        if type(metadata_verified) is not bool:

            raise ValueError(
                "metadata_verified must be boolean."
            )

        if not reuse_authorized:

            raise PermissionError(
                "Content reuse authorization is required."
            )

        now = self._now()

        with self._connect() as connection:

            cursor = connection.execute(
                """
                INSERT INTO processing_jobs (

                    source_id,
                    platform,
                    video_id,
                    video_url,
                    title,
                    channel_name,
                    category,
                    detector,
                    max_clips,
                    priority,
                    status,
                    max_attempts,
                    reuse_authorized,
                    metadata_verified,
                    source_credit,
                    created_at,
                    updated_at

                )

                VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?
                )

                ON CONFLICT(platform, video_id)
                DO NOTHING
                """,
                (
                    source_id,
                    platform,
                    video_id,
                    video_url,
                    title,
                    channel_name,
                    category,
                    detector,
                    max_clips,
                    priority,
                    "pending",
                    max_attempts,
                    int(reuse_authorized),
                    int(metadata_verified),
                    source_credit,
                    now,
                    now
                )
            )

            if cursor.rowcount == 1:

                return cursor.lastrowid

            return None

    # ==========================================
    # JOB RETRIEVAL
    # ==========================================

    @staticmethod
    def _decode_job(row):

        if row is None:
            return None

        job = dict(row)

        job["reuse_authorized"] = bool(
            job["reuse_authorized"]
        )

        job["metadata_verified"] = bool(
            job["metadata_verified"]
        )

        job["result"] = (
            json.loads(job["result_json"])
            if job["result_json"] is not None
            else None
        )

        return job

    def get_job(self, job_id):

        with self._connect() as connection:

            row = connection.execute(
                """
                SELECT *
                FROM processing_jobs
                WHERE id = ?
                """,
                (job_id,)
            ).fetchone()

        return self._decode_job(row)

    def get_job_by_video(
        self,
        video_id,
        platform="youtube"
    ):

        with self._connect() as connection:

            row = connection.execute(
                """
                SELECT *
                FROM processing_jobs
                WHERE platform = ?
                  AND video_id = ?
                """,
                (platform, video_id)
            ).fetchone()

        return self._decode_job(row)

    def get_jobs(
        self,
        status=None,
        source_id=None,
        limit=100
    ):

        if type(limit) is not int or limit < 1:

            raise ValueError(
                "Limit must be a positive integer."
            )

        query = """
            SELECT *
            FROM processing_jobs
            WHERE 1 = 1
        """

        parameters = []

        if status is not None:

            if status not in self.VALID_STATUSES:

                raise ValueError(
                    f"Invalid status: {status}"
                )

            query += " AND status = ?"
            parameters.append(status)

        if source_id is not None:

            query += " AND source_id = ?"
            parameters.append(source_id)

        query += """
            ORDER BY priority DESC, created_at ASC, id ASC
            LIMIT ?
        """

        parameters.append(limit)

        with self._connect() as connection:

            rows = connection.execute(
                query,
                parameters
            ).fetchall()

        return [
            self._decode_job(row)
            for row in rows
        ]

    def job_exists(
        self,
        video_id,
        platform="youtube"
    ):

        return (
            self.get_job_by_video(
                video_id,
                platform
            )
            is not None
        )

    # ==========================================
    # ATOMIC JOB CLAIMING
    # ==========================================

    def claim_next_job(
        self,
        worker_id,
        max_concurrent_jobs=1,
        require_metadata_verified=True
    ):

        if (
            not isinstance(worker_id, str)
            or not worker_id.strip()
        ):

            raise ValueError(
                "worker_id is required."
            )

        if (
            type(max_concurrent_jobs) is not int
            or max_concurrent_jobs < 1
        ):

            raise ValueError(
                "max_concurrent_jobs must be positive."
            )

        if type(require_metadata_verified) is not bool:

            raise ValueError(
                "require_metadata_verified must be boolean."
            )

        now = self._now()

        token = uuid.uuid4().hex

        with self._connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            running_jobs = connection.execute(
                """
                SELECT COUNT(*)
                FROM processing_jobs
                WHERE status = 'running'
                """
            ).fetchone()[0]

            if running_jobs >= max_concurrent_jobs:

                return None

            query = """
                SELECT id
                FROM processing_jobs

                WHERE status IN (
                    'pending',
                    'retry_wait'
                )

                  AND reuse_authorized = 1

                  AND attempts < max_attempts

                  AND (
                      next_attempt_at IS NULL
                      OR next_attempt_at <= ?
                  )
            """

            if require_metadata_verified:

                query += """
                    AND metadata_verified = 1
                """

            query += """
                ORDER BY priority DESC,
                         created_at ASC,
                         id ASC

                LIMIT 1
            """

            row = connection.execute(
                query,
                (now,)
            ).fetchone()

            if row is None:

                return None

            job_id = row["id"]

            connection.execute(
                """
                UPDATE processing_jobs

                SET status = 'running',

                    worker_id = ?,

                    claim_token = ?,

                    attempts = attempts + 1,

                    heartbeat_at = ?,

                    started_at = ?,

                    updated_at = ?,

                    next_attempt_at = NULL,

                    error_message = NULL

                WHERE id = ?
                """,
                (
                    worker_id,
                    token,
                    now,
                    now,
                    now,
                    job_id
                )
            )

            claimed_job = connection.execute(
                """
                SELECT *
                FROM processing_jobs
                WHERE id = ?
                """,
                (job_id,)
            ).fetchone()

            return self._decode_job(
                claimed_job
            )

    # ==========================================
    # WORKER HEARTBEAT
    # ==========================================

    def heartbeat(
        self,
        job_id,
        worker_id,
        claim_token
    ):

        now = self._now()

        with self._connect() as connection:

            cursor = connection.execute(
                """
                UPDATE processing_jobs

                SET heartbeat_at = ?,

                    updated_at = ?

                WHERE id = ?

                  AND status = 'running'

                  AND worker_id = ?

                  AND claim_token = ?
                """,
                (
                    now,
                    now,
                    job_id,
                    worker_id,
                    claim_token
                )
            )

            return cursor.rowcount == 1

    # ==========================================
    # SUCCESSFUL COMPLETION
    # ==========================================

    def mark_completed(
        self,
        job_id,
        worker_id,
        claim_token,
        result=None
    ):

        now = self._now()

        result_json = json.dumps(
            result or {},
            ensure_ascii=False
        )

        with self._connect() as connection:

            cursor = connection.execute(
                """
                UPDATE processing_jobs

                SET status = 'completed',

                    completed_at = ?,

                    updated_at = ?,

                    result_json = ?,
                    metadata_verified = CASE WHEN ? THEN 1 ELSE metadata_verified END,

                    error_message = NULL,

                    worker_id = NULL,

                    claim_token = NULL,

                    heartbeat_at = NULL,

                    next_attempt_at = NULL

                WHERE id = ?

                  AND status = 'running'

                  AND worker_id = ?

                  AND claim_token = ?
                """,
                (
                    now,
                    now,
                    result_json,
                    int((result or {}).get("metadata_verified") is True),
                    job_id,
                    worker_id,
                    claim_token
                )
            )

            return cursor.rowcount == 1

    # ==========================================
    # RETRY AND FAILURE MANAGEMENT
    # ==========================================

    @staticmethod
    def _retry_delay(
        attempts,
        initial_delay,
        max_delay
    ):

        if (
            type(initial_delay) is not int
            or initial_delay < 1
            or type(max_delay) is not int
            or max_delay < initial_delay
        ):

            raise ValueError(
                "Invalid retry delay configuration."
            )

        delay = initial_delay

        for _ in range(max(0, attempts - 1)):

            delay = min(delay * 2, max_delay)

            if delay == max_delay:

                break

        return delay

    def mark_failed(
        self,
        job_id,
        worker_id,
        claim_token,
        error,
        retryable=True,
        retry_delay_seconds=60,
        max_retry_delay_seconds=900
    ):

        with self._connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute(
                """
                SELECT attempts, max_attempts

                FROM processing_jobs

                WHERE id = ?

                  AND status = 'running'

                  AND worker_id = ?

                  AND claim_token = ?
                """,
                (
                    job_id,
                    worker_id,
                    claim_token
                )
            ).fetchone()

            if row is None:

                return None

            can_retry = (
                retryable
                and row["attempts"] < row["max_attempts"]
            )

            now = self.clock()

            if can_retry:

                delay = self._retry_delay(
                    row["attempts"],
                    retry_delay_seconds,
                    max_retry_delay_seconds
                )

                status = "retry_wait"

                next_attempt = (
                    now + timedelta(seconds=delay)
                ).isoformat()

                completed_at = None

            else:

                status = "failed"

                next_attempt = None

                completed_at = now.isoformat()

            connection.execute(
                """
                UPDATE processing_jobs

                SET status = ?,

                    error_message = ?,

                    next_attempt_at = ?,

                    completed_at = ?,

                    updated_at = ?,

                    worker_id = NULL,

                    claim_token = NULL,

                    heartbeat_at = NULL

                WHERE id = ?
                """,
                (
                    status,
                    str(error),
                    next_attempt,
                    completed_at,
                    now.isoformat(),
                    job_id
                )
            )

            return status

    # ==========================================
    # INTERRUPTED JOB DETECTION
    # ==========================================

    def release_interrupted(self,job_id,worker_id,claim_token):
        """Only after the owner confirms its executor terminated; no failure budget spent."""
        with self._connect() as connection:
            return connection.execute("""UPDATE processing_jobs SET status='pending',
                attempts=MAX(0,attempts-1), worker_id=NULL, claim_token=NULL,
                heartbeat_at=NULL, next_attempt_at=NULL, completed_at=NULL,
                error_message='Paused by orderly shutdown', updated_at=?
                WHERE id=? AND status='running' AND worker_id=? AND claim_token=?""",
                (self._now(),job_id,worker_id,claim_token)).rowcount==1

    def defer_for_storage(self, job_id, worker_id, claim_token, reason, delay_seconds=1200):
        """Release a stopped executor without consuming a failure attempt."""
        now=self.clock()
        with self._connect() as c:
            return c.execute("""UPDATE processing_jobs SET status='retry_wait',
                attempts=MAX(0,attempts-1), worker_id=NULL, claim_token=NULL,
                heartbeat_at=NULL, next_attempt_at=?, completed_at=NULL,
                error_message=?, updated_at=?
                WHERE id=? AND status='running' AND worker_id=? AND claim_token=?""",
                ((now+timedelta(seconds=delay_seconds)).isoformat(),str(reason),now.isoformat(),
                 job_id,worker_id,claim_token)).rowcount==1

    def get_stale_jobs(
        self,
        stale_after_seconds=180
    ):

        if (
            type(stale_after_seconds) is not int
            or stale_after_seconds < 1
        ):

            raise ValueError(
                "Invalid stale timeout."
            )

        cutoff = (
            self.clock()
            - timedelta(seconds=stale_after_seconds)
        ).isoformat()

        with self._connect() as connection:

            rows = connection.execute(
                """
                SELECT *
                FROM processing_jobs

                WHERE status = 'running'

                  AND COALESCE(
                      heartbeat_at,
                      started_at,
                      updated_at
                  ) <= ?

                ORDER BY id
                """,
                (cutoff,)
            ).fetchall()

        return [
            self._decode_job(row)
            for row in rows
        ]

    # ==========================================
    # INTERRUPTED JOB RECOVERY
    # ==========================================

    def recover_stale_jobs(
        self,
        stale_after_seconds=180,
        retry_delay_seconds=60,
        max_retry_delay_seconds=900,
        confirmed_worker_stopped=False
    ):

        if not confirmed_worker_stopped:

            raise RuntimeError(
                "Confirm the previous worker has stopped "
                "before recovering abandoned jobs."
            )

        if (
            type(stale_after_seconds) is not int
            or stale_after_seconds < 1
        ):

            raise ValueError(
                "Invalid stale timeout."
            )

        now = self.clock()

        if now.utcoffset() is None:
            raise ValueError("Recovery clock must be timezone-aware.")
        cutoff = now - timedelta(seconds=stale_after_seconds)

        recovered = []

        with self._connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            rows = connection.execute(
                """
                SELECT *
                FROM processing_jobs

                WHERE status = 'running'

                """
            ).fetchall()

            for row in rows:
                # ISO timestamp strings with different offsets do not sort in
                # chronological order. Unknown/future leases remain protected.
                try:
                    stamp = datetime.fromisoformat(row["heartbeat_at"] or row["started_at"] or row["updated_at"])
                    if stamp.utcoffset() is None or stamp > cutoff:
                        continue
                except (ValueError, TypeError, OverflowError):
                    continue

                if row["attempts"] < row["max_attempts"]:

                    status = "retry_wait"

                    delay = self._retry_delay(
                        row["attempts"],
                        retry_delay_seconds,
                        max_retry_delay_seconds
                    )

                    next_attempt = (
                        now + timedelta(seconds=delay)
                    ).isoformat()

                    completed_at = None

                else:

                    status = "failed"

                    next_attempt = None

                    completed_at = now.isoformat()

                connection.execute(
                    """
                    UPDATE processing_jobs

                    SET status = ?,

                        next_attempt_at = ?,

                        completed_at = ?,

                        updated_at = ?,

                        error_message = ?,

                        worker_id = NULL,

                        claim_token = NULL,

                        heartbeat_at = NULL

                    WHERE id = ?
                    """,
                    (
                        status,
                        next_attempt,
                        completed_at,
                        now.isoformat(),
                        "Previous worker stopped unexpectedly.",
                        row["id"]
                    )
                )

                recovered.append({
                    "job_id": row["id"],
                    "status": status
                })

        return recovered

    # ==========================================
    # JOB PRIORITY
    # ==========================================

    def update_priority(
        self,
        job_id,
        priority
    ):

        if type(priority) is not int:

            raise ValueError(
                "Priority must be an integer."
            )

        with self._connect() as connection:

            cursor = connection.execute(
                """
                UPDATE processing_jobs

                SET priority = ?,

                    updated_at = ?

                WHERE id = ?

                  AND status IN (
                      'pending',
                      'retry_wait'
                  )
                """,
                (
                    priority,
                    self._now(),
                    job_id
                )
            )

            return cursor.rowcount == 1

    # ==========================================
    # METADATA VERIFICATION
    # ==========================================

    def mark_metadata_verified(self, job_id):

        with self._connect() as connection:

            cursor = connection.execute(
                """
                UPDATE processing_jobs

                SET metadata_verified = 1,

                    updated_at = ?

                WHERE id = ?

                  AND reuse_authorized = 1

                  AND status IN (
                      'pending',
                      'retry_wait'
                  )
                """,
                (
                    self._now(),
                    job_id
                )
            )

            return cursor.rowcount == 1

    # ==========================================
    # JOB CANCELLATION
    # ==========================================

    def cancel_job(
        self,
        job_id,
        reason="Cancelled by operator."
    ):

        now = self._now()

        with self._connect() as connection:

            cursor = connection.execute(
                """
                UPDATE processing_jobs

                SET status = 'cancelled',

                    error_message = ?,

                    next_attempt_at = NULL,

                    completed_at = ?,

                    updated_at = ?

                WHERE id = ?

                  AND status IN (
                      'pending',
                      'retry_wait'
                  )
                """,
                (
                    reason,
                    now,
                    now,
                    job_id
                )
            )

            return cursor.rowcount == 1

    # ==========================================
    # MANUAL RETRY
    # ==========================================

    def retry_job(self, job_id):

        with self._connect() as connection:

            cursor = connection.execute(
                """
                UPDATE processing_jobs

                SET status = 'pending',

                    attempts = 0,

                    completed_at = NULL,

                    next_attempt_at = NULL,

                    started_at = NULL,

                    worker_id = NULL,

                    claim_token = NULL,

                    heartbeat_at = NULL,

                    metadata_verified = 0,

                    error_message = NULL,

                    result_json = NULL,

                    updated_at = ?

                WHERE id = ?

                  AND status = 'failed'

                  AND reuse_authorized = 1
                """,
                (
                    self._now(),
                    job_id
                )
            )

            return cursor.rowcount == 1

    # ==========================================
    # QUEUE STATISTICS
    # ==========================================

    def stats(self):

        statistics = {
            "total_jobs": 0
        }

        for status in sorted(self.VALID_STATUSES):

            statistics[status] = 0

        with self._connect() as connection:

            rows = connection.execute(
                """
                SELECT status, COUNT(*) AS count
                FROM processing_jobs
                GROUP BY status
                """
            ).fetchall()

        for row in rows:

            count = row["count"]

            statistics[row["status"]] = count

            statistics["total_jobs"] += count

        return statistics
