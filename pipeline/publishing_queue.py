import hashlib
import json
import sqlite3

from pathlib import Path
from datetime import datetime, timezone
from contextlib import contextmanager


class PublishingQueue:

    VALID_STATUSES = {
        "pending_review",
        "approved",
        "scheduled",
        "uploading",
        "uploaded",
        "published",
        "failed",
        "rejected"
    }

    # =====================================
    # Initialization
    # =====================================

    def __init__(
        self,
        database_path="database/publishing_queue.db"
    ):

        self.database_path = Path(database_path)

        self.database_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        self.initialize_database()

    @staticmethod
    def timestamp():

        return datetime.now(timezone.utc).isoformat()

    @contextmanager
    def connect(self):

        connection = sqlite3.connect(
            self.database_path,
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

    # =====================================
    # Database initialization
    # =====================================

    def initialize_database(self):

        with self.connect() as connection:

            connection.execute(
                "PRAGMA journal_mode=WAL"
            )

            connection.execute("""
                CREATE TABLE IF NOT EXISTS publishing_queue (

                    id INTEGER PRIMARY KEY AUTOINCREMENT,

                    clip_id TEXT NOT NULL,

                    video_hash TEXT NOT NULL,

                    video_path TEXT NOT NULL,

                    title TEXT NOT NULL,

                    description TEXT,

                    hashtags TEXT,

                    category TEXT,

                    source_credit TEXT,

                    source_url TEXT,

                    highlight_score REAL,

                    duration REAL,

                    channel_id TEXT NOT NULL DEFAULT 'default',

                    status TEXT NOT NULL DEFAULT 'pending_review',

                    scheduled_at TEXT,

                    published_at TEXT,

                    youtube_video_id TEXT,

                    youtube_url TEXT,

                    attempts INTEGER DEFAULT 0,

                    error_message TEXT,

                    created_at TEXT NOT NULL,

                    updated_at TEXT NOT NULL,

                    UNIQUE(video_hash, channel_id)
                )
            """)

            connection.execute("""CREATE TABLE IF NOT EXISTS local_source_receipts (
                queue_id INTEGER PRIMARY KEY, channel_id TEXT NOT NULL,
                clip_hash TEXT NOT NULL, source_receipt TEXT NOT NULL
            )""")
            connection.execute("""
                CREATE INDEX IF NOT EXISTS idx_queue_status
                ON publishing_queue(status)
            """)

            connection.execute("""
                CREATE INDEX IF NOT EXISTS idx_queue_schedule
                ON publishing_queue(scheduled_at)
            """)

    # =====================================
    # File hashing
    # =====================================

    @staticmethod
    def calculate_hash(video_path):

        sha256 = hashlib.sha256()

        with open(video_path, "rb") as file:

            while True:

                chunk = file.read(1024 * 1024)

                if not chunk:
                    break

                sha256.update(chunk)

        return sha256.hexdigest()

    # =====================================
    # Add individual clip
    # =====================================

    def add_clip(
        self,
        metadata,
        channel_id="default",
        auto_approve=False
    ):

        video_path = Path(
            metadata["video_path"]
        ).resolve()

        if not video_path.is_file():

            raise FileNotFoundError(video_path)

        video_hash = self.calculate_hash(
            video_path
        )

        now = self.timestamp()
        local_receipt = metadata.get('_local_source_receipt')
        if local_receipt is not None:
            from pipeline.local_source_policy import valid
            if not valid(local_receipt) or metadata.get('source_url'):
                raise ValueError('Invalid local source receipt')
            auto_approve=False

        status = (
            "approved"
            if auto_approve
            else "pending_review"
        )

        with self.connect() as connection:

            cursor = connection.execute("""
                INSERT INTO publishing_queue (

                    clip_id,
                    video_hash,
                    video_path,
                    title,
                    description,
                    hashtags,
                    category,
                    source_credit,
                    source_url,
                    highlight_score,
                    duration,
                    channel_id,
                    status,
                    created_at,
                    updated_at

                )

                VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?
                )

                ON CONFLICT(video_hash, channel_id)
                DO NOTHING

            """, (

                metadata["clip_id"],

                video_hash,

                str(video_path),

                metadata["title"],

                metadata.get("description", ""),

                json.dumps(
                    metadata.get("hashtags", []),
                    ensure_ascii=False
                ),

                metadata.get("category", "general"),

                metadata.get("source_credit"),

                metadata.get("source_url"),

                metadata.get("highlight_score", 0),

                metadata.get("duration", 0),

                channel_id,

                status,

                now,

                now

            ))

            inserted = cursor.rowcount == 1
            if inserted and local_receipt is not None:
                connection.execute('INSERT INTO local_source_receipts VALUES (?,?,?,?)',
                    (cursor.lastrowid,channel_id,video_hash,json.dumps(local_receipt)))

        return inserted

    # =====================================
    # Add multiple clips
    # =====================================

    def add_all(
        self,
        metadata_list,
        channel_id="default",
        auto_approve=False
    ):

        added = 0
        duplicates = 0
        failed = 0

        for metadata in metadata_list:

            try:

                inserted = self.add_clip(

                    metadata,

                    channel_id=channel_id,

                    auto_approve=auto_approve

                )

                if inserted:

                    added += 1

                    print(
                        f"[QUEUE] Added: "
                        f"{metadata['clip_id']}"
                    )

                else:

                    duplicates += 1

                    print(
                        f"[QUEUE] Duplicate skipped: "
                        f"{metadata['clip_id']}"
                    )

            except (
                OSError,
                KeyError,
                sqlite3.Error,
                TypeError,
                ValueError
            ) as error:

                failed += 1

                print(
                    f"[QUEUE ERROR] {error}"
                )

        return {

            "added": added,

            "duplicates": duplicates,

            "failed": failed

        }

    # =====================================
    # Convert database row
    # =====================================

    @staticmethod
    def row_to_clip(row):

        if row is None:

            return None

        clip = dict(row)

        clip["hashtags"] = json.loads(
            clip["hashtags"] or "[]"
        )

        return clip

    # =====================================
    # Retrieve a single clip
    # =====================================

    def get_clip(self, queue_id):

        with self.connect() as connection:

            row = connection.execute("""

                SELECT *

                FROM publishing_queue

                WHERE id = ?

            """, (queue_id,)).fetchone()

        return self.row_to_clip(row)

    # =====================================
    # Retrieve multiple clips
    # =====================================

    def get_clips(self, status=None):

        if (
            status is not None
            and status not in self.VALID_STATUSES
        ):

            raise ValueError(
                f"Invalid queue status: {status}"
            )

        with self.connect() as connection:

            if status:

                rows = connection.execute("""

                    SELECT *

                    FROM publishing_queue

                    WHERE status = ?

                    ORDER BY created_at ASC, id ASC

                """, (status,)).fetchall()

            else:

                rows = connection.execute("""

                    SELECT *

                    FROM publishing_queue

                    ORDER BY created_at ASC, id ASC

                """).fetchall()

        return [
            self.row_to_clip(row)
            for row in rows
        ]

    # =====================================
    # Approve clip
    # =====================================

    def approve_clip(self, queue_id):

        with self.connect() as connection:

            cursor = connection.execute("""

                UPDATE publishing_queue

                SET status = 'approved',

                    updated_at = ?,

                    error_message = NULL

                WHERE id = ?

                AND status = 'pending_review'

                AND youtube_video_id IS NULL

            """, (

                self.timestamp(),

                queue_id

            ))

            return cursor.rowcount == 1

    # =====================================
    # Reject clip
    # =====================================

    def reject_clip(self, queue_id):

        with self.connect() as connection:

            cursor = connection.execute("""

                UPDATE publishing_queue

                SET status = 'rejected',

                    updated_at = ?

                WHERE id = ?

                AND status IN (

                    'pending_review',

                    'approved'

                )

                AND youtube_video_id IS NULL

            """, (

                self.timestamp(),

                queue_id

            ))

            return cursor.rowcount == 1

    # =====================================
    # Mark upload as started
    # =====================================

    def mark_uploading(self, queue_id):

        with self.connect() as connection:

            cursor = connection.execute("""

                UPDATE publishing_queue

                SET status = 'uploading',

                    attempts = attempts + 1,

                    updated_at = ?,

                    error_message = NULL

                WHERE id = ?

                AND status = 'approved'

                AND youtube_video_id IS NULL

            """, (

                self.timestamp(),

                queue_id

            ))

            return cursor.rowcount == 1

    # =====================================
    # Mark upload as completed
    # =====================================

    def mark_uploaded(
        self,
        queue_id,
        youtube_video_id,
        youtube_url
    ):

        if not youtube_video_id:

            raise ValueError(
                "YouTube video ID cannot be empty"
            )

        now = self.timestamp()

        with self.connect() as connection:

            cursor = connection.execute("""

                UPDATE publishing_queue

                SET status = 'uploaded',

                    youtube_video_id = ?,

                    youtube_url = ?,

                    updated_at = ?,

                    error_message = NULL

                WHERE id = ?

                AND status = 'uploading'

                AND youtube_video_id IS NULL

            """, (

                youtube_video_id,

                youtube_url,

                now,

                queue_id

            ))

            return cursor.rowcount == 1

    # =====================================
    # Record confirmed publication
    # =====================================

    def mark_published(self, queue_id):

        now = self.timestamp()

        with self.connect() as connection:

            cursor = connection.execute("""

                UPDATE publishing_queue

                SET status = 'published',

                    published_at = ?,

                    updated_at = ?,

                    error_message = NULL

                WHERE id = ?

                AND status = 'uploaded'

                AND youtube_video_id IS NOT NULL

            """, (

                now,

                now,

                queue_id

            ))

            return cursor.rowcount == 1

    # =====================================
    # Record failed upload
    # =====================================

    def mark_failed(
        self,
        queue_id,
        error_message
    ):

        with self.connect() as connection:

            cursor = connection.execute("""

                UPDATE publishing_queue

                SET status = 'failed',

                    error_message = ?,

                    updated_at = ?

                WHERE id = ?

                AND status = 'uploading'

                AND youtube_video_id IS NULL

            """, (

                str(error_message),

                self.timestamp(),

                queue_id

            ))

            return cursor.rowcount == 1

    # =====================================
    # Queue statistics
    # =====================================

    def get_statistics(self):

        statistics = {

            status: 0

            for status in sorted(
                self.VALID_STATUSES
            )

        }

        with self.connect() as connection:

            rows = connection.execute("""

                SELECT status, COUNT(*) AS total

                FROM publishing_queue

                GROUP BY status

            """).fetchall()

        for row in rows:

            statistics[row["status"]] = (
                row["total"]
            )

        statistics["total"] = sum(
            statistics.values()
        )

        return statistics