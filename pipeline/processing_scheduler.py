import logging

from dataclasses import dataclass, asdict

from pipeline.source_config import SourceConfigManager
from pipeline.source_registry import SourceRegistry
from pipeline.processing_queue import ProcessingQueue
from pipeline.backfill import MARKER


logger = logging.getLogger(
    "clipforge.processing_scheduler"
)


@dataclass
class SchedulerResult:

    scanned: int = 0

    enqueued: int = 0

    duplicates: int = 0

    unauthorized: int = 0

    disabled_sources: int = 0

    invalid_sources: int = 0

    filtered: int = 0

    reconciled: int = 0

    errors: int = 0

    def to_dict(self):

        return asdict(self)


class ProcessingScheduler:

    def __init__(
        self,
        config,
        registry=None,
        queue=None,
        config_manager=None
    ):

        self.config = config

        self.settings = config.get(
            "processing", {}
        )

        source_settings = config.get(
            "source_monitor", {}
        )

        self.registry = registry or SourceRegistry(
            source_settings.get(
                "database_path",
                "database/source_registry.db"
            )
        )

        self.queue = queue or ProcessingQueue(
            self.settings.get(
                "database_path",
                "database/processing_queue.db"
            )
        )

        self.config_manager = (
            config_manager
            or SourceConfigManager(
                source_settings.get(
                    "sources_file",
                    "sources.yaml"
                )
            )
        )

        self.batch_size = self.settings.get(
            "scheduler_batch_size",
            100
        )

        if (
            type(self.batch_size) is not int
            or self.batch_size < 1
        ):

            raise ValueError(
                "Invalid scheduler batch size."
            )

    # ==========================================
    # ELIGIBILITY CHECK
    # ==========================================

    def evaluate_candidate(
        self,
        video,
        source
    ):

        if source is None:

            return False, "missing_source"

        if not source.enabled:

            return False, "disabled_source"

        if not source.reuse_authorized:

            return False, "unauthorized"

        if video["platform"] != source.platform:

            return False, "invalid_source"

        registered_source = self.registry.get_source(
            source.id
        )

        if registered_source is None:

            return False, "invalid_source"

        # Require the configured channel ID to match
        # the identity established by source monitoring.

        if (
            not source.channel_id
            or source.channel_id
            != registered_source["channel_id"]
        ):

            return False, "invalid_source"

        if video["status"] != "discovered":

            return False, "filtered"

        duration = video.get(
            "duration_seconds"
        )

        if duration is None:

            return False, "filtered"

        if duration < source.min_duration_seconds:

            return False, "filtered"

        if duration > source.max_duration_seconds:

            return False, "filtered"

        return True, None

    # ==========================================
    # SOURCE STATUS SYNCHRONIZATION
    # ==========================================

    def synchronize_job(self, job):

        status_mapping = {

            "pending": "queued",

            "retry_wait": "queued",

            "running": "processing",

            "completed": "processed",

            "failed": "failed",

            "cancelled": "skipped"
        }

        video = self.registry.get_video(
            job["video_id"],
            job["platform"]
        )

        if video is None:

            return False

        if video["source_id"] != job["source_id"]:

            return False

        if video["status"] == "baseline":

            return False

        target_status = status_mapping[
            job["status"]
        ]

        if video["status"] == target_status:

            return False

        return self.registry.update_video_status(

            video_id=job["video_id"],

            platform=job["platform"],

            status=target_status,

            error_message=job.get(
                "error_message"
            )
        )

    # ==========================================
    # CRASH RECONCILIATION
    # ==========================================

    def reconcile_discovered_jobs(
        self,
        sources,
        limit=100
    ):

        reconciled = 0
        # Walk all relevant registry statuses in bounded pages. Reconciliation
        # reflects durable jobs, not current permission to create new work.
        for status in ("discovered", "queued", "processing", "processed", "failed", "skipped"):
            cursor = None
            while True:
                videos = self.registry.get_videos(status=status, limit=limit, before_id=cursor)
                if not videos:
                    break
                cursor = videos[-1]["id"]
                for video in videos:
                    job = self.queue.get_job_by_video(video["video_id"], video["platform"])
                    if job is not None and self.synchronize_job(job):
                        reconciled += 1

        return reconciled

    # ==========================================
    # SCHEDULE DISCOVERED VIDEOS
    # ==========================================

    def run_once(self, force=False):

        result = SchedulerResult()
        from pipeline.local_source_policy import local_only
        if local_only(self.config): return result

        if not self.settings.get("enabled", False):

            logger.info(
                "Processing is disabled."
            )

            return result

        if (
            not force
            and not self.settings.get(
                "auto_enqueue",
                False
            )
        ):

            logger.info(
                "Automatic enqueueing is disabled."
            )

            return result

        configured_sources = (
            self.config_manager.load()
        )

        sources = {
            source.id: source
            for source in configured_sources
        }

        result.reconciled = (
            self.reconcile_discovered_jobs(
                sources,
                limit=self.batch_size
            )
        )

        cursor = getattr(self, "_candidate_cursor", None)
        videos = self.registry.get_videos(status="discovered", limit=self.batch_size, before_id=cursor)
        if not videos and cursor is not None:
            videos = self.registry.get_videos(status="discovered", limit=self.batch_size)
        self._candidate_cursor = videos[-1]["id"] if videos else None

        for video in videos:

            result.scanned += 1

            source = sources.get(
                video["source_id"]
            )

            eligible, reason = (
                self.evaluate_candidate(
                    video,
                    source
                )
            )

            if not eligible:

                if reason == "unauthorized":

                    result.unauthorized += 1

                elif reason == "disabled_source":

                    result.disabled_sources += 1

                elif reason in {
                    "missing_source",
                    "invalid_source"
                }:

                    result.invalid_sources += 1

                else:

                    result.filtered += 1

                continue

            try:

                existing_job = self.queue.get_job_by_video(
                    video["video_id"],
                    video["platform"]
                )

                if existing_job is not None:

                    result.duplicates += 1

                    if self.synchronize_job(
                        existing_job
                    ):

                        result.reconciled += 1

                    continue

                job_id = self.queue.add_job(

                    source_id=source.id,

                    platform=video["platform"],

                    video_id=video["video_id"],

                    video_url=video["video_url"],

                    title=video.get("title"),

                    channel_name=source.name,

                    category=source.category,

                    detector=source.detector,

                    max_clips=source.max_clips,

                    priority=self.settings.get(
                        "default_priority",
                        100
                    ) - (1 if video.get("error_message") == MARKER else 0),

                    max_attempts=self.settings.get(
                        "max_attempts",
                        3
                    ),

                    reuse_authorized=True,

                    metadata_verified=False,

                    source_credit=(
                        source.source_credit
                        or source.name
                    )
                )

                if job_id is None:

                    result.duplicates += 1

                    job = self.queue.get_job_by_video(
                        video["video_id"],
                        video["platform"]
                    )

                else:

                    result.enqueued += 1

                    job = self.queue.get_job(job_id)

                if job is not None:

                    self.synchronize_job(job)

            except Exception:

                result.errors += 1

                logger.exception(
                    "Unable to schedule video %s",
                    video["video_id"]
                )

        return result