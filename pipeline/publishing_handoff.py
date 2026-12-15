import json
import sqlite3
import logging

from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone
from dataclasses import dataclass, asdict

from pipeline.processing_queue import ProcessingQueue
from pipeline.publishing_queue import PublishingQueue
from pipeline.source_config import SourceConfigManager
from pipeline.source_registry import SourceRegistry


logger = logging.getLogger(
    "clipforge.publishing_handoff"
)


@dataclass
class HandoffResult:

    scanned: int = 0

    completed: int = 0

    clips_added: int = 0

    duplicates: int = 0

    blocked: int = 0

    failed: int = 0

    def to_dict(self):

        return asdict(self)


class PublishingHandoff:

    def __init__(self, config):

        self.config = config

        self.processing = config.get(
            "processing", {}
        )

        self.publishing = config.get(
            "publishing", {}
        )

        self.source_settings = config.get(
            "source_monitor", {}
        )

        self.queue = ProcessingQueue(

            self.processing.get(

                "database_path",

                "database/processing_queue.db"
            )
        )

        self.registry = SourceRegistry(

            self.source_settings.get(

                "database_path",

                "database/source_registry.db"
            )
        )

        self.config_manager = SourceConfigManager(

            self.source_settings.get(

                "sources_file",

                "sources.yaml"
            )
        )

        self.database_path = self.queue.database_path

        self.initialize_database()

    @staticmethod
    def now():

        return datetime.now(
            timezone.utc
        ).isoformat()

    def connect(self):

        connection = sqlite3.connect(

            str(self.database_path),

            timeout=30
        )

        connection.row_factory = sqlite3.Row

        return connection

    def initialize_database(self):

        with closing(self.connect()) as connection:

            with connection:

                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS publishing_handoffs (

                        job_id INTEGER PRIMARY KEY,

                        status TEXT NOT NULL,

                        attempts INTEGER NOT NULL DEFAULT 0,

                        clips_added INTEGER NOT NULL DEFAULT 0,

                        duplicates INTEGER NOT NULL DEFAULT 0,

                        last_error TEXT,

                        updated_at TEXT NOT NULL,

                        completed_at TEXT

                    )
                    """
                )

    def get_handoff(self, job_id):

        with closing(self.connect()) as connection:

            row = connection.execute(
                """
                SELECT *
                FROM publishing_handoffs
                WHERE job_id = ?
                """,
                (job_id,)
            ).fetchone()

        return dict(row) if row else None

    def record(
        self,
        job_id,
        status,
        clips_added=0,
        duplicates=0,
        error=None
    ):

        now = self.now()

        completed_at = (

            now

            if status == "completed"

            else None
        )

        with closing(self.connect()) as connection:

            with connection:

                connection.execute(
                    """
                    INSERT INTO publishing_handoffs (

                        job_id,
                        status,
                        attempts,
                        clips_added,
                        duplicates,
                        last_error,
                        updated_at,
                        completed_at

                    )

                    VALUES (?, ?, 1, ?, ?, ?, ?, ?)

                    ON CONFLICT(job_id)

                    DO UPDATE SET

                        status = excluded.status,

                        attempts = publishing_handoffs.attempts + 1,

                        clips_added =
                            publishing_handoffs.clips_added
                            + excluded.clips_added,

                        duplicates =
                            publishing_handoffs.duplicates
                            + excluded.duplicates,

                        last_error = excluded.last_error,

                        updated_at = excluded.updated_at,

                        completed_at = excluded.completed_at
                    """,
                    (
                        job_id,
                        status,
                        clips_added,
                        duplicates,
                        error,
                        now,
                        completed_at
                    )
                )

    def get_candidates(self, limit=100):

        with closing(self.connect()) as connection:

            rows = connection.execute(
                """
                SELECT jobs.id

                FROM processing_jobs AS jobs

                LEFT JOIN publishing_handoffs AS handoffs
                    ON jobs.id = handoffs.job_id

                WHERE jobs.status = 'completed'

                  AND (
                      handoffs.status IS NULL
                      OR handoffs.status != 'completed'
                  )

                ORDER BY
                    COALESCE(handoffs.updated_at, '') ASC,
                    jobs.id ASC

                LIMIT ?
                """,
                (limit,)
            ).fetchall()

        return [
            self.queue.get_job(row["id"])
            for row in rows
        ]

    def verify_authorization(
        self,
        job,
        sources
    ):

        source = sources.get(
            job["source_id"]
        )

        if source is None:

            return False

        if not source.enabled:

            return False

        if not source.reuse_authorized:

            return False

        if not job["reuse_authorized"]:

            return False

        result = job.get("result") or {}

        metadata = result.get(
            "source_metadata", {}
        )

        if metadata.get("video_id") != job["video_id"]:

            return False

        if metadata.get("channel_id") != source.channel_id:

            return False

        registered_source = self.registry.get_source(
            source.id
        )

        if registered_source is None:

            return False

        if (
            registered_source["channel_id"]
            != source.channel_id
        ):

            return False

        return True

    def load_metadata(self, job):

        result = job.get("result") or {}

        report = result.get("report") or {}

        count = report.get("clips_generated")
        if type(count) is not int or count < 0:
            raise ValueError("Invalid generated clip count.")
        if count == 0:
            if report.get("clips") or report.get("metadata_generated", 0):
                raise ValueError("Inconsistent empty clip report.")
            return []

        metadata_path = report.get(
            "publishing_metadata_path"
        )

        if not metadata_path:

            raise RuntimeError(
                "Publishing metadata path unavailable."
            )

        workspace = Path(
            result["workspace"]
        ).resolve()

        path = Path(
            metadata_path
        ).resolve()

        if not path.is_relative_to(workspace):

            raise RuntimeError(
                "Publishing metadata outside job workspace."
            )

        if not path.is_file():

            raise FileNotFoundError(path)

        metadata = json.loads(

            path.read_text(
                encoding="utf-8"
            )
        )

        if not isinstance(metadata, list):

            raise ValueError(
                "Invalid publishing metadata."
            )

        if not metadata:

            raise ValueError(
                "Generated clips have no publishing metadata."
            )

        if len(metadata) != count or report.get("metadata_generated") != count:
            raise ValueError("Publishing metadata count mismatch.")
        rendered = report.get("clips")
        if not isinstance(rendered, list) or len(rendered) != count:
            raise ValueError("Rendered clip count mismatch.")
        expected = {Path(item["video"]).resolve() for item in rendered}
        seen = set()
        source_url = (result.get("source_metadata") or {}).get("video_url")
        if not source_url:
            raise ValueError("Verified source URL missing.")
        for item in metadata:
            if not isinstance(item, dict):
                raise ValueError("Invalid clip metadata item.")
            clip_path = Path(item["video_path"]).resolve()
            if (not clip_path.is_relative_to(workspace / "clips")
                    or not clip_path.is_file() or clip_path not in expected
                    or clip_path in seen):
                raise ValueError("Invalid or duplicate rendered clip path.")
            if item.get("source_url") != source_url:
                raise ValueError("Publishing source URL mismatch.")
            seen.add(clip_path)
        return metadata

    def run_once(self, limit=100):

        result = HandoffResult()
        from pipeline.local_source_policy import local_only
        if local_only(self.config): return result

        if not self.publishing.get(
            "enabled", False
        ):

            return result

        sources = {

            source.id: source

            for source in self.config_manager.load()
        }

        publishing_queue = PublishingQueue(

            database_path=self.publishing.get(

                "database_path",

                "database/publishing_queue.db"
            )
        )

        candidates = self.get_candidates(limit)

        for job in candidates:

            result.scanned += 1

            try:

                if not self.verify_authorization(
                    job,
                    sources
                ):

                    self.record(

                        job["id"],

                        "blocked",

                        error="Authorization verification failed."
                    )

                    result.blocked += 1

                    continue

                metadata = self.load_metadata(job)
                if self.config.get("automation_policy",{}).get("enabled") is True:
                    from pipeline.automation_policy import limits,verify_media,valid_highlight
                    lo,hi=limits(self.config,job.get("source_id"))
                    checked=[]
                    rendered={str(Path(x["video"]).resolve()):x for x in ((job.get("result") or {}).get("report") or {}).get("clips",[])}
                    for item in metadata:
                        try:
                            if not valid_highlight(rendered[str(Path(item["video_path"]).resolve())],lo,hi): raise ValueError("Clip content duration violates policy")
                            verify_media(item["video_path"],minimum=lo,maximum=hi+10,vertical=True)
                            checked.append(item)
                        except Exception:
                            logger.warning("Clip rejected by automation quality gate for job %s",job["id"])
                    metadata=checked

                if not metadata:

                    self.record(
                        job["id"],
                        "completed"
                    )

                    result.completed += 1

                    continue

                if self.config.get('editing_v12',{}).get('enabled') is True:
                    from pipeline.intelligent_editing import eligible
                    # Per-clip review; preserve held clips instead of dropping them.
                    cfg=dict(self.config,editing_v12=dict(self.config['editing_v12'],pause_uploads=False))
                    auto=self.config.get('automation_policy',{}).get('mode') in {'automatic_private','automatic_public'}
                    response={'added':0,'duplicates':0,'failed':0}
                    for item in metadata:
                        part=publishing_queue.add_all([item],channel_id=self.publishing.get('channel_id','default'),auto_approve=auto and eligible(cfg,item))
                        for key in response: response[key]+=part.get(key,0)
                else:
                    response = publishing_queue.add_all(

                        metadata,

                        channel_id=self.publishing.get(
                            "channel_id",
                            "default"
                        ),

                        auto_approve=self.config.get("automation_policy",{}).get("mode") in {"automatic_private", "automatic_public"}
                    )

                if self.config.get("duplicates", {}).get("enabled", False) is True:
                    from pipeline.duplicate_intelligence import index_registered_metadata
                    index_registered_metadata(publishing_queue, metadata, self.publishing.get("channel_id", "default"))

                added = response.get("added", 0)

                duplicates = response.get(
                    "duplicates", 0
                )

                failed = response.get("failed", 0)

                result.clips_added += added

                result.duplicates += duplicates

                if failed:

                    self.record(

                        job["id"],

                        "failed",

                        clips_added=added,

                        duplicates=duplicates,

                        error=f"{failed} clips failed registration."
                    )

                    result.failed += 1

                else:

                    self.record(

                        job["id"],

                        "completed",

                        clips_added=added,

                        duplicates=duplicates
                    )

                    result.completed += 1

            except Exception as error:

                self.record(

                    job["id"],

                    "failed",

                    error=str(error)
                )

                result.failed += 1

                logger.exception(
                    "Publishing handoff failed for job %s",
                    job["id"]
                )

        return result