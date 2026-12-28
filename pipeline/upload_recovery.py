import sqlite3
import math

from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta


class UploadRecoveryManager:

    VALID_STATES = {
        "ready",
        "uploading",
        "retry_wait",
        "reconciliation_required",
        "completed",
        "failed"
    }

    def __init__(
        self,
        database_path="database/publishing_queue.db",
        max_attempts=5,
        initial_delay=60,
        max_delay=1800,
        clock=None
    ):

        self.database_path = Path(database_path)

        self.database_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        for name, value in (
            ("max_attempts", max_attempts),
            ("initial_delay", initial_delay),
            ("max_delay", max_delay)
        ):

            if type(value) is not int or value < 1:

                raise ValueError(
                    f"{name} must be a positive integer."
                )

        if max_delay < initial_delay:

            raise ValueError(
                "Maximum retry delay is too small."
            )

        self.max_attempts = max_attempts
        self.initial_delay = initial_delay
        self.max_delay = max_delay

        self.clock = clock or (
            lambda: datetime.now(timezone.utc)
        )

        self.initialize_database()

    @contextmanager
    def connect(self):

        connection = sqlite3.connect(
            str(self.database_path),
            timeout=30
        )

        connection.row_factory = sqlite3.Row

        try:

            yield connection

            connection.commit()

        except Exception:

            connection.rollback()

            raise

        finally:

            connection.close()

    def now(self):

        return self.clock().isoformat()

    def initialize_database(self):

        with self.connect() as connection:

            connection.execute(
                "PRAGMA journal_mode=WAL"
            )

            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS upload_recovery (

                    queue_id INTEGER PRIMARY KEY,

                    state TEXT NOT NULL DEFAULT 'ready',

                    attempts INTEGER NOT NULL DEFAULT 0,

                    session_uri TEXT,

                    uploaded_bytes INTEGER NOT NULL DEFAULT 0,

                    total_bytes INTEGER,

                    stored_path TEXT,

                    video_hash TEXT,

                    destination_channel_id TEXT,

                    next_retry_at TEXT,

                    last_error TEXT,

                    youtube_video_id TEXT,

                    created_at TEXT NOT NULL,

                    updated_at TEXT NOT NULL,

                    completed_at TEXT

                )
                """
            )

            columns = {row[1] for row in connection.execute("PRAGMA table_info(upload_recovery)")}
            if "privacy_status" not in columns:
                connection.execute("ALTER TABLE upload_recovery ADD COLUMN privacy_status TEXT NOT NULL DEFAULT 'private'")
            if "publish_at" not in columns:
                connection.execute("ALTER TABLE upload_recovery ADD COLUMN publish_at TEXT")
            if "schedule_confirmed" not in columns:
                connection.execute("ALTER TABLE upload_recovery ADD COLUMN schedule_confirmed INTEGER NOT NULL DEFAULT 0")
            if "visibility_hold" not in columns:
                connection.execute("ALTER TABLE upload_recovery ADD COLUMN visibility_hold INTEGER NOT NULL DEFAULT 0")

            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                    idx_upload_recovery_state

                ON upload_recovery(state)
                """
            )

    def get_state(self, queue_id):

        with self.connect() as connection:

            row = connection.execute(
                """
                SELECT *
                FROM upload_recovery
                WHERE queue_id = ?
                """,
                (queue_id,)
            ).fetchone()

        return dict(row) if row else None

    def get_states(
        self,
        state=None,
        include_session=False
    ):

        with self.connect() as connection:

            if state is None:

                rows = connection.execute(
                    """
                    SELECT *
                    FROM upload_recovery
                    ORDER BY queue_id
                    """
                ).fetchall()

            else:

                if state not in self.VALID_STATES:

                    raise ValueError(
                        "Invalid upload recovery state."
                    )

                rows = connection.execute(
                    """
                    SELECT *
                    FROM upload_recovery
                    WHERE state = ?
                    ORDER BY queue_id
                    """,
                    (state,)
                ).fetchall()

        results = []

        for row in rows:

            item = dict(row)

            if not include_session:

                item["has_session"] = bool(
                    item.pop("session_uri", None)
                )

            results.append(item)

        return results

    def begin_attempt(
        self,
        queue_id,
        stored_path,
        video_hash,
        total_bytes,
        destination_channel_id,
        privacy_status="private",
        publish_at=None
    ):

        if publish_at is not None:
            from pipeline.lifecycle import utc
            publish_at=utc(publish_at).isoformat()
            if privacy_status != "private": raise ValueError("Scheduled upload must be private.")
        if privacy_status not in {"private", "public"}:
            raise ValueError("Invalid upload privacy.")

        if (
            type(total_bytes) is not int
            or total_bytes < 1
        ):

            raise ValueError(
                "Invalid video file size."
            )

        if not destination_channel_id:

            raise ValueError(
                "Destination channel is required."
            )

        now = self.now()

        with self.connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            clip = connection.execute(
                "SELECT status, video_hash, youtube_video_id FROM publishing_queue WHERE id = ?",
                (queue_id,)
            ).fetchone()
            if (clip is None or clip["video_hash"] != video_hash
                    or clip["youtube_video_id"] or clip["status"] not in {"approved", "uploading", "failed"}):
                raise RuntimeError("Invalid publishing queue reservation.")

            row = connection.execute(
                """
                SELECT *
                FROM upload_recovery
                WHERE queue_id = ?
                """,
                (queue_id,)
            ).fetchone()

            if publish_at is not None and connection.execute(
                "SELECT 1 FROM upload_recovery WHERE destination_channel_id=? AND publish_at=? AND queue_id<>?",
                (destination_channel_id,publish_at,queue_id)
            ).fetchone():
                raise RuntimeError("Scheduled slot already reserved.")

            if row is not None:

                if row["privacy_status"] != privacy_status or row["publish_at"] != publish_at:
                    raise RuntimeError("Upload privacy changed; reconcile the existing attempt first.")

                if row["state"] in {
                    "uploading",
                    "completed",
                    "failed",
                    "reconciliation_required"
                }:

                    raise RuntimeError(
                        "Upload cannot be started in its current state."
                    )

                if row["attempts"] >= self.max_attempts:

                    raise RuntimeError(
                        "Maximum upload attempts reached."
                    )

                if (
                    row["next_retry_at"]
                    and row["next_retry_at"] > now
                ):

                    raise RuntimeError(
                        "Upload retry cooldown is active."
                    )

                if (
                    row["video_hash"] != video_hash
                    or row["total_bytes"] != total_bytes
                    or row["destination_channel_id"]
                    != destination_channel_id
                ):

                    raise RuntimeError(
                        "Upload identity changed."
                    )

                connection.execute(
                    """
                    UPDATE upload_recovery

                    SET state = 'uploading',

                        attempts = attempts + 1,

                        stored_path = ?,

                        next_retry_at = NULL,

                        last_error = NULL,

                        updated_at = ?

                    WHERE queue_id = ?
                    """,
                    (
                        str(stored_path),
                        now,
                        queue_id
                    )
                )

            else:

                connection.execute(
                    """
                    INSERT INTO upload_recovery (

                        queue_id,
                        state,
                        attempts,
                        stored_path,
                        video_hash,
                        total_bytes,
                        destination_channel_id,
                        privacy_status,
                        publish_at,
                        created_at,
                        updated_at

                    )

                    VALUES (
                        ?, 'uploading', 1,
                        ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    (
                        queue_id,
                        str(stored_path),
                        video_hash,
                        total_bytes,
                        destination_channel_id,
                        privacy_status,
                        publish_at,
                        now,
                        now
                    )
                )

            if row is None and clip["status"] == "failed":
                raise RuntimeError("Legacy failed upload requires reconciliation.")
            connection.execute(
                "UPDATE publishing_queue SET status='uploading', attempts=attempts+?, updated_at=? WHERE id=?",
                (0 if row is None and clip["status"] == "uploading" else 1, now, queue_id)
            )

        return self.get_state(queue_id)

    def save_progress(
        self,
        queue_id,
        session_uri,
        uploaded_bytes
    ):

        if not session_uri:

            raise ValueError(
                "Upload session URI is required."
            )

        if (
            type(uploaded_bytes) is not int
            or uploaded_bytes < 0
        ):

            raise ValueError(
                "Invalid upload progress."
            )

        with self.connect() as connection:

            cursor = connection.execute(
                """
                UPDATE upload_recovery

                SET session_uri = ?,

                    uploaded_bytes = ?,

                    updated_at = ?

                WHERE queue_id = ?

                  AND state = 'uploading'

                  AND total_bytes >= ?

                  AND (
                      session_uri IS NULL
                      OR session_uri = ?
                  )
                """,
                (
                    session_uri,
                    uploaded_bytes,
                    self.now(),
                    queue_id,
                    uploaded_bytes,
                    session_uri
                )
            )

            return cursor.rowcount == 1

    def calculate_delay(self, attempts):

        delay = self.initial_delay

        for _ in range(max(0, attempts - 1)):

            delay = min(
                delay * 2,
                self.max_delay
            )

            if delay == self.max_delay:

                break

        return delay

    def record_failure(
        self,
        queue_id,
        error,
        retryable=True,
        definitely_not_started=False
    ):

        with self.connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute(
                """
                SELECT *
                FROM upload_recovery
                WHERE queue_id = ?
                """,
                (queue_id,)
            ).fetchone()

            if row is None:

                raise ValueError(
                    "Upload recovery record not found."
                )

            if row["state"] != "uploading":

                raise RuntimeError(
                    "Upload is not currently active."
                )

            next_retry = None

            safe_to_retry = (
                bool(row["session_uri"])
                or definitely_not_started
            )

            if not safe_to_retry:

                state = "reconciliation_required"

            elif (
                retryable
                and row["attempts"] < self.max_attempts
            ):

                state = "retry_wait"

                delay = self.calculate_delay(
                    row["attempts"]
                )

                next_retry = (
                    self.clock()
                    + timedelta(seconds=delay)
                ).isoformat()

            elif row["session_uri"]:

                state = "reconciliation_required"

            else:

                state = "failed"

            release_slot = (
                state == "failed"
                and definitely_not_started
                and not row["session_uri"]
                and not row["youtube_video_id"]
            )

            connection.execute(
                """
                UPDATE upload_recovery

                SET state = ?,

                    next_retry_at = ?,

                    last_error = ?,

                    publish_at = CASE WHEN ? THEN NULL ELSE publish_at END,

                    schedule_confirmed = CASE WHEN ? THEN 0 ELSE schedule_confirmed END,

                    updated_at = ?

                WHERE queue_id = ?
                """,
                (
                    state,
                    next_retry,
                    str(error),
                    1 if release_slot else 0,
                    1 if release_slot else 0,
                    self.now(),
                    queue_id
                )
            )

        return state

    def defer_prestart_limit(self, queue_id, reason):
        """Undo a zero-side-effect pre-upload attempt when YouTube hits a remote upload/rate limit."""
        now = self.now()
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT state, attempts, session_uri, youtube_video_id FROM upload_recovery WHERE queue_id = ?",
                (queue_id,)
            ).fetchone()
            if (row is None or row["state"] != "uploading"
                    or row["session_uri"] or row["youtube_video_id"]):
                return False
            if row["attempts"] <= 1:
                connection.execute("DELETE FROM upload_recovery WHERE queue_id = ?", (queue_id,))
            else:
                connection.execute(
                    """
                    UPDATE upload_recovery
                    SET state = 'retry_wait',
                        attempts = attempts - 1,
                        publish_at = NULL,
                        schedule_confirmed = 0,
                        next_retry_at = ?,
                        last_error = ?,
                        updated_at = ?
                    WHERE queue_id = ?
                    """,
                    (now, str(reason)[:240], now, queue_id),
                )
            connection.execute(
                """
                UPDATE publishing_queue
                SET status = 'approved',
                    attempts = MAX(0, attempts - 1),
                    error_message = NULL,
                    updated_at = ?
                WHERE id = ? AND status = 'uploading' AND youtube_video_id IS NULL
                """,
                (now, queue_id),
            )
            return True

    def require_reconciliation(
        self,
        queue_id,
        reason
    ):

        with self.connect() as connection:

            cursor = connection.execute(
                """
                UPDATE upload_recovery

                SET state = 'reconciliation_required',

                    next_retry_at = NULL,

                    last_error = ?,

                    updated_at = ?

                WHERE queue_id = ?

                  AND state IN (
                      'uploading',
                      'retry_wait'
                  )
                """,
                (
                    str(reason),
                    self.now(),
                    queue_id
                )
            )

            return cursor.rowcount == 1

    def mark_completed(
        self,
        queue_id,
        youtube_video_id,
        observed_privacy=None
    ):

        if not youtube_video_id:

            raise ValueError(
                "YouTube video ID is required."
            )

        now = self.now()

        with self.connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            if connection.execute(
                "SELECT 1 FROM publishing_queue WHERE youtube_video_id=? AND id<>?",
                (youtube_video_id, queue_id)
            ).fetchone():
                raise RuntimeError("YouTube video already assigned to another queue entry.")

            cursor = connection.execute(
                """
                UPDATE upload_recovery

                SET state = 'completed',

                    youtube_video_id = ?,

                    uploaded_bytes = total_bytes,

                    session_uri = NULL,

                    next_retry_at = NULL,

                    last_error = NULL,

                    completed_at = ?,

                    updated_at = ?

                WHERE queue_id = ?

                  AND state IN (
                      'uploading',
                      'reconciliation_required',
                      'retry_wait'
                  )
                """,
                (
                    youtube_video_id,
                    now,
                    now,
                    queue_id
                )
            )

            if cursor.rowcount != 1:

                return False

            # Commit the safety hold in the same transaction as the remote ID;
            # an orchestrator restart must not erase an unexpected visibility result.
            if observed_privacy is not None:
                connection.execute("UPDATE upload_recovery SET visibility_hold=CASE WHEN privacy_status=? THEN 0 ELSE 1 END WHERE queue_id=?",(observed_privacy,queue_id))

            queue_cursor = connection.execute(
                """
                UPDATE publishing_queue

                SET status = 'uploaded',

                    youtube_video_id = ?,

                    youtube_url = ?,

                    updated_at = ?,

                    error_message = NULL

                WHERE id = ?

                  AND status IN (
                      'uploading',
                      'failed',
                      'approved'
                  )

                  AND (
                      youtube_video_id IS NULL
                      OR youtube_video_id = ?
                  )
                """,
                (
                    youtube_video_id,

                    "https://www.youtube.com/watch?v="
                    + youtube_video_id,

                    now,
                    queue_id,
                    youtube_video_id
                )
            )

            if queue_cursor.rowcount != 1:

                raise RuntimeError(
                    "Publishing queue completion failed."
                )

        return True

    def recover_interrupted(
        self,
        confirmed_worker_stopped=False
    ):

        if not confirmed_worker_stopped:

            raise RuntimeError(
                "Confirm the previous publishing worker "
                "has stopped before recovery."
            )

        recovered = []

        for row in self.get_states(
            state="uploading",
            include_session=True
        ):

            state = self.record_failure(

                row["queue_id"],

                "Publishing worker interrupted.",

                retryable=True
            )

            recovered.append({

                "queue_id": row["queue_id"],

                "state": state
            })

        return recovered

    def can_retry(self, queue_id):

        state = self.get_state(queue_id)

        if state is None:

            return False

        if state["state"] != "retry_wait":

            return False

        if state["attempts"] >= self.max_attempts:

            return False

        return (

            state["next_retry_at"] is None

            or state["next_retry_at"] <= self.now()
        )

    def seconds_until_retry(self, queue_id):

        state = self.get_state(queue_id)

        if not state or not state["next_retry_at"]:

            return 0

        next_retry = datetime.fromisoformat(
            state["next_retry_at"]
        )

        seconds = (
            next_retry - self.clock()
        ).total_seconds()

        return max(
            0,
            math.ceil(seconds)
        )
    def get_orphaned_uploads(self):

        with self.connect() as connection:

            rows = connection.execute(
                """
                SELECT queue.*

                FROM publishing_queue AS queue

                LEFT JOIN upload_recovery AS recovery
                    ON queue.id = recovery.queue_id

                WHERE queue.status = 'uploading'

                  AND queue.youtube_video_id IS NULL

                  AND recovery.queue_id IS NULL
                """
            ).fetchall()

        return [dict(row) for row in rows]

    def recover_orphaned_uploads(
        self,
        confirmed_worker_stopped=False
    ):

        if not confirmed_worker_stopped:

            raise RuntimeError(
                "Previous publishing worker must be stopped."
            )

        recovered = []

        now = self.now()

        with self.connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            rows = connection.execute(
                """
                SELECT queue.id, queue.video_hash

                FROM publishing_queue AS queue

                LEFT JOIN upload_recovery AS recovery
                    ON queue.id = recovery.queue_id

                WHERE queue.status = 'uploading'

                  AND queue.youtube_video_id IS NULL

                  AND recovery.queue_id IS NULL
                """
            ).fetchall()

            for row in rows:

                connection.execute(
                    """
                    INSERT INTO upload_recovery (

                        queue_id,
                        state,
                        attempts,
                        video_hash,
                        last_error,
                        created_at,
                        updated_at
                    )

                    VALUES (
                        ?,
                        'reconciliation_required',
                        1,
                        ?,
                        ?,
                        ?,
                        ?
                    )
                    """,
                    (
                        row["id"],
                        row["video_hash"],
                        "Interrupted upload with no recovery record.",
                        now,
                        now
                    )
                )

                recovered.append(row["id"])

        return recovered
    def reconcile_confirmed_upload(
        self,
        queue_id,
        youtube_video_id,
        confirmed=False
    ):

        import re

        if not confirmed:

            raise RuntimeError(
                "Manual verification is required."
            )

        if not re.fullmatch(
            r"[A-Za-z0-9_-]{11}",
            youtube_video_id
        ):

            raise ValueError(
                "Invalid YouTube video ID."
            )

        state = self.get_state(queue_id)

        if state is None:

            raise ValueError(
                "Recovery record not found."
            )

        if state["state"] != "reconciliation_required":

            raise RuntimeError(
                "Upload does not require reconciliation."
            )

        return self.mark_completed(
            queue_id,
            youtube_video_id
        )
    def stats(self):

        statistics = {

            state: 0

            for state in sorted(self.VALID_STATES)
        }

        with self.connect() as connection:

            rows = connection.execute(
                """
                SELECT state, COUNT(*) AS count

                FROM upload_recovery

                GROUP BY state
                """
            ).fetchall()

        for row in rows:

            statistics[row["state"]] = row["count"]

        statistics["total"] = sum(
            statistics.values()
        )

        return statistics