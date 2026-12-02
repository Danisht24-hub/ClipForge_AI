import sqlite3

from pathlib import Path
from datetime import datetime, timezone
from contextlib import contextmanager


class SourceRegistry:

    VALID_STATUSES = {
        "baseline",
        "discovered",
        "queued",
        "processing",
        "processed",
        "skipped",
        "failed",
    }

    def __init__(
        self,
        database_path="database/source_registry.db"
    ):

        self.database_path = Path(database_path)

        self.database_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        self._initialize_database()

    @staticmethod
    def _now():

        return datetime.now(timezone.utc).isoformat()

    @contextmanager
    def _connect(self):

        connection = sqlite3.connect(
            str(self.database_path),
            timeout=30
        )

        connection.row_factory = sqlite3.Row

        try:

            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 30000")

            yield connection

            connection.commit()

        except Exception:

            connection.rollback()
            raise

        finally:

            connection.close()

    def _initialize_database(self):

        with self._connect() as connection:

            connection.execute("PRAGMA journal_mode = WAL")

            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS monitored_sources (

                    source_id TEXT PRIMARY KEY,

                    source_name TEXT NOT NULL,

                    platform TEXT NOT NULL,

                    channel_id TEXT,

                    initialized INTEGER NOT NULL DEFAULT 0,

                    last_checked_at TEXT,

                    created_at TEXT NOT NULL,

                    updated_at TEXT NOT NULL

                );


                CREATE TABLE IF NOT EXISTS discovered_videos (

                    id INTEGER PRIMARY KEY AUTOINCREMENT,

                    source_id TEXT NOT NULL,

                    platform TEXT NOT NULL,

                    video_id TEXT NOT NULL,

                    title TEXT,

                    video_url TEXT NOT NULL,

                    duration_seconds INTEGER,

                    published_at TEXT,

                    discovered_at TEXT NOT NULL,

                    updated_at TEXT NOT NULL,

                    status TEXT NOT NULL DEFAULT 'discovered',

                    error_message TEXT,

                    UNIQUE(platform, video_id),

                    FOREIGN KEY(source_id)
                        REFERENCES monitored_sources(source_id)

                );


                CREATE INDEX IF NOT EXISTS idx_video_status

                    ON discovered_videos(status);


                CREATE INDEX IF NOT EXISTS idx_video_source

                    ON discovered_videos(source_id);


                CREATE INDEX IF NOT EXISTS idx_video_discovered

                    ON discovered_videos(discovered_at);

                """
            )

    # ==========================================
    # SOURCE MANAGEMENT
    # ==========================================

    def register_source(
        self,
        source_id,
        source_name,
        platform="youtube",
        channel_id=None
    ):

        now = self._now()

        with self._connect() as connection:

            connection.execute(
                """
                INSERT INTO monitored_sources (

                    source_id,
                    source_name,
                    platform,
                    channel_id,
                    created_at,
                    updated_at

                )

                VALUES (?, ?, ?, ?, ?, ?)

                ON CONFLICT(source_id)

                DO UPDATE SET

                    source_name = excluded.source_name,

                    updated_at = excluded.updated_at

                WHERE monitored_sources.platform = excluded.platform

                  AND monitored_sources.channel_id IS excluded.channel_id

                """,
                (
                    source_id,
                    source_name,
                    platform,
                    channel_id,
                    now,
                    now
                )
            )

            row = connection.execute(
                """
                SELECT platform, channel_id
                FROM monitored_sources
                WHERE source_id = ?
                """,
                (source_id,)
            ).fetchone()

            if (
                row["platform"] != platform
                or row["channel_id"] != channel_id
            ):

                raise ValueError(
                    "Source identity changed. Use a new source ID."
                )

    def get_source(self, source_id):

        with self._connect() as connection:

            row = connection.execute(
                """
                SELECT *
                FROM monitored_sources
                WHERE source_id = ?
                """,
                (source_id,)
            ).fetchone()

        return dict(row) if row else None

    def get_sources(self):

        with self._connect() as connection:

            rows = connection.execute(
                """
                SELECT *
                FROM monitored_sources
                ORDER BY source_id
                """
            ).fetchall()

        return [dict(row) for row in rows]

    def is_initialized(self, source_id):

        source = self.get_source(source_id)

        return bool(
            source and source["initialized"]
        )

    def mark_initialized(self, source_id):

        with self._connect() as connection:

            connection.execute(
                """
                UPDATE monitored_sources

                SET initialized = 1,
                    updated_at = ?

                WHERE source_id = ?
                """,
                (
                    self._now(),
                    source_id
                )
            )

    def update_last_checked(self, source_id):

        now = self._now()

        with self._connect() as connection:

            connection.execute(
                """
                UPDATE monitored_sources

                SET last_checked_at = ?,
                    updated_at = ?

                WHERE source_id = ?
                """,
                (
                    now,
                    now,
                    source_id
                )
            )

    # ==========================================
    # VIDEO MANAGEMENT
    # ==========================================

    def register_video(
        self,
        source_id,
        video_id,
        video_url,
        platform="youtube",
        title=None,
        duration_seconds=None,
        published_at=None,
        status="discovered"
    ):

        if status not in self.VALID_STATUSES:

            raise ValueError(
                f"Invalid video status: {status}"
            )

        if not video_id or not video_url:

            raise ValueError(
                "Video ID and URL are required."
            )

        now = self._now()

        with self._connect() as connection:

            cursor = connection.execute(
                """
                INSERT INTO discovered_videos (

                    source_id,
                    platform,
                    video_id,
                    title,
                    video_url,
                    duration_seconds,
                    published_at,
                    discovered_at,
                    updated_at,
                    status

                )

                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)

                ON CONFLICT(platform, video_id)
                DO NOTHING
                """,
                (
                    source_id,
                    platform,
                    video_id,
                    title,
                    video_url,
                    duration_seconds,
                    published_at,
                    now,
                    now,
                    status
                )
            )

            inserted = cursor.rowcount == 1

        return inserted

    def video_exists(
        self,
        video_id,
        platform="youtube"
    ):

        with self._connect() as connection:

            row = connection.execute(
                """
                SELECT 1
                FROM discovered_videos

                WHERE platform = ?
                  AND video_id = ?
                """,
                (
                    platform,
                    video_id
                )
            ).fetchone()

        return row is not None

    def get_video(
        self,
        video_id,
        platform="youtube"
    ):

        with self._connect() as connection:

            row = connection.execute(
                """
                SELECT *
                FROM discovered_videos

                WHERE platform = ?
                  AND video_id = ?
                """,
                (
                    platform,
                    video_id
                )
            ).fetchone()

        return dict(row) if row else None

    def get_videos(
        self,
        source_id=None,
        status=None,
        limit=100,
        before_id=None
    ):

        if type(limit) is not int or limit < 1:

            raise ValueError(
                "Limit must be a positive integer."
            )

        query = """
            SELECT *
            FROM discovered_videos
            WHERE 1 = 1
        """

        parameters = []

        if source_id is not None:

            query += " AND source_id = ?"
            parameters.append(source_id)

        if status is not None:

            if status not in self.VALID_STATUSES:

                raise ValueError(
                    f"Invalid status: {status}"
                )

            query += " AND status = ?"
            parameters.append(status)

        if before_id is not None:
            query += " AND id < ?"
            parameters.append(before_id)

        query += """
            ORDER BY id DESC
            LIMIT ?
        """

        parameters.append(limit)

        with self._connect() as connection:

            rows = connection.execute(
                query,
                parameters
            ).fetchall()

        return [dict(row) for row in rows]

    def update_video_status(
        self,
        video_id,
        status,
        platform="youtube",
        error_message=None
    ):

        if status not in self.VALID_STATUSES:

            raise ValueError(
                f"Invalid status: {status}"
            )

        with self._connect() as connection:

            cursor = connection.execute(
                """
                UPDATE discovered_videos

                SET status = ?,

                    error_message = ?,

                    updated_at = ?

                WHERE platform = ?

                  AND video_id = ?
                """,
                (
                    status,
                    error_message,
                    self._now(),
                    platform,
                    video_id
                )
            )

            return cursor.rowcount == 1
    def register_batch(
        self,
        source_id,
        videos,
        initialize=False
    ):

        now = self._now()

        inserted_videos = []
        known_videos = []

        with self._connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            source = connection.execute(
                """
                SELECT platform
                FROM monitored_sources
                WHERE source_id = ?
                """,
                (source_id,)
            ).fetchone()

            if source is None:

                raise ValueError(
                    f"Unknown source: {source_id}"
                )

            for video in videos:

                status = video.get(
                    "status",
                    "discovered"
                )

                if status not in self.VALID_STATUSES:

                    raise ValueError(
                        f"Invalid status: {status}"
                    )

                platform = video.get(
                    "platform",
                    "youtube"
                )

                if platform != source["platform"]:

                    raise ValueError(
                        "Video platform does not match source."
                    )

                if not video.get("video_id") or not video.get("video_url"):

                    raise ValueError(
                        "Video ID and URL are required."
                    )

                cursor = connection.execute(
                    """
                    INSERT INTO discovered_videos (
                        source_id,
                        platform,
                        video_id,
                        title,
                        video_url,
                        duration_seconds,
                        published_at,
                        discovered_at,
                        updated_at,
                        status,
                        error_message
                    )

                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)

                    ON CONFLICT(platform, video_id)
                    DO NOTHING
                    """,
                    (
                        source_id,
                        platform,
                        video["video_id"],
                        video.get("title"),
                        video["video_url"],
                        video.get("duration_seconds"),
                        video.get("published_at"),
                        now,
                        now,
                        status,
                        video.get("error_message")
                    )
                )

                if cursor.rowcount == 1:

                    inserted_videos.append(
                        video["video_id"]
                    )

                else:

                    known_videos.append(
                        video["video_id"]
                    )

            connection.execute(
                """
                UPDATE monitored_sources

                SET initialized = CASE
                        WHEN ? = 1 THEN 1
                        ELSE initialized
                    END,

                    last_checked_at = ?,

                    updated_at = ?

                WHERE source_id = ?
                """,
                (
                    int(initialize),
                    now,
                    now,
                    source_id
                )
            )

        return {
            "inserted": inserted_videos,
            "known": known_videos
        }
    def reconsider_video(
        self,
        source_id,
        video_id,
        platform="youtube",
        title=None,
        duration_seconds=None,
        published_at=None,
        status="discovered",
        error_message=None
    ):

        if status not in {"discovered", "skipped"}:
            raise ValueError(
                "Invalid reconsideration status."
            )

        temporary_reasons = (
            "Livestream currently active.",
            "Video is not ready.",
            "Video duration requires verification."
        )

        with self._connect() as connection:

            cursor = connection.execute(
                """
                UPDATE discovered_videos

                SET title = COALESCE(?, title),

                    duration_seconds = COALESCE(
                        ?, duration_seconds
                    ),

                    published_at = COALESCE(
                        ?, published_at
                    ),

                    status = ?,

                    error_message = ?,

                    updated_at = ?

                WHERE source_id = ?

                  AND platform = ?

                  AND video_id = ?

                  AND status = 'skipped'

                  AND error_message IN (?, ?, ?)
                """,
                (
                    title,
                    duration_seconds,
                    published_at,
                    status,
                    error_message,
                    self._now(),
                    source_id,
                    platform,
                    video_id,
                    *temporary_reasons
                )
            )

            return cursor.rowcount == 1
    # ==========================================
    # STATISTICS
    # ==========================================

    def stats(self):

        with self._connect() as connection:

            total_sources = connection.execute(
                """
                SELECT COUNT(*)
                FROM monitored_sources
                """
            ).fetchone()[0]

            initialized_sources = connection.execute(
                """
                SELECT COUNT(*)
                FROM monitored_sources
                WHERE initialized = 1
                """
            ).fetchone()[0]

            total_videos = connection.execute(
                """
                SELECT COUNT(*)
                FROM discovered_videos
                """
            ).fetchone()[0]

            rows = connection.execute(
                """
                SELECT status, COUNT(*) AS count

                FROM discovered_videos

                GROUP BY status
                """
            ).fetchall()

        statistics = {

            "total_sources": total_sources,

            "initialized_sources": initialized_sources,

            "total_videos": total_videos,

        }

        for status in sorted(self.VALID_STATUSES):

            statistics[status] = 0

        for row in rows:

            statistics[row["status"]] = row["count"]

        return statistics