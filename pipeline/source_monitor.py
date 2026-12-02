from dataclasses import dataclass, asdict

from pipeline.source_config import SourceConfig
from pipeline.source_registry import SourceRegistry
from pipeline.youtube_discovery import YouTubeDiscoveryEngine


@dataclass
class MonitorResult:

    source_id: str
    source_name: str

    first_run: bool = False

    discovered: int = 0
    baseline: int = 0
    known: int = 0
    new: int = 0
    skipped: int = 0
    eligible: int = 0

    reevaluated: int = 0
    recovered: int = 0

    success: bool = False

    error: str | None = None

    def to_dict(self):

        return asdict(self)


class SourceMonitor:

    TEMPORARY_SKIP_REASONS = {
        "Livestream currently active.",
        "Video is not ready.",
        "Video duration requires verification."
    }

    def __init__(
        self,
        registry: SourceRegistry,
        discovery_engine: YouTubeDiscoveryEngine,
        first_run_policy="baseline",
        discover_videos=True,
        discover_shorts=False,
        discover_livestreams=False
    ):

        if first_run_policy not in (
            "baseline",
            "process_existing"
        ):
            raise ValueError(
                "Invalid first run policy."
            )

        self.registry = registry

        self.discovery_engine = discovery_engine

        self.first_run_policy = first_run_policy

        self.discover_videos = discover_videos

        self.discover_shorts = discover_shorts

        self.discover_livestreams = discover_livestreams

    # ==========================================
    # VIDEO ELIGIBILITY
    # ==========================================

    def evaluate_video(self, source, video):

        if not source.reuse_authorized:
            return False, "Content reuse not authorized."

        if video.is_live:
            return False, "Livestream currently active."

        if video.live_status in {
            "is_upcoming",
            "post_live"
        }:
            return False, "Video is not ready."

        if (
            video.was_live
            and not self.discover_livestreams
        ):
            return False, "Livestream archives disabled."

        if (
            video.is_short
            and not self.discover_shorts
        ):
            return False, "Shorts discovery disabled."

        if video.availability in {
            "private",
            "subscriber_only",
            "premium_only",
            "needs_auth"
        }:
            return False, "Restricted video availability."

        if video.duration_seconds is None:
            return False, "Video duration requires verification."

        if (
            video.duration_seconds
            < source.min_duration_seconds
        ):
            return False, "Video below minimum duration."

        if (
            video.duration_seconds
            > source.max_duration_seconds
        ):
            return False, "Video exceeds maximum duration."

        return True, None

    # ==========================================
    # VIDEO RE-EVALUATION
    # ==========================================

    def reevaluate_video(
        self,
        source,
        video,
        result
    ):

        existing = self.registry.get_video(
            video.video_id,
            video.platform
        )

        if existing is None:
            return

        if existing["source_id"] != source.id:
            return

        if existing["status"] != "skipped":
            return

        if existing["error_message"] not in (
            self.TEMPORARY_SKIP_REASONS
        ):
            return

        eligible, reason = self.evaluate_video(
            source,
            video
        )

        new_status = (
            "discovered"
            if eligible
            else "skipped"
        )

        updated = self.registry.reconsider_video(
            source_id=source.id,
            video_id=video.video_id,
            platform=video.platform,
            title=video.title,
            duration_seconds=video.duration_seconds,
            published_at=video.published_at,
            status=new_status,
            error_message=reason
        )

        if updated:

            result.reevaluated += 1

            if eligible:

                result.recovered += 1

                result.eligible += 1

    # ==========================================
    # SOURCE MONITORING
    # ==========================================

    def check_source(
        self,
        source: SourceConfig
    ):

        result = MonitorResult(
            source_id=source.id,
            source_name=source.name
        )

        try:

            source.validate()

            if not source.enabled:

                raise ValueError(
                    "Source is disabled."
                )

            if not any((
                self.discover_videos,
                self.discover_shorts,
                self.discover_livestreams
            )):

                raise ValueError(
                    "All discovery types are disabled."
                )

            # Discover videos.

            videos = self.discovery_engine.discover(
                source,
                discover_videos=self.discover_videos,
                discover_shorts=self.discover_shorts,
                discover_livestreams=(
                    self.discover_livestreams
                )
            )

            result.discovered = len(videos)

            # Verify channel identity.

            channel_ids = {
                video.channel_id
                for video in videos
                if video.channel_id
            }

            if source.channel_id:
                channel_ids.add(source.channel_id)

            if len(channel_ids) > 1:

                raise ValueError(
                    "Multiple channel identities detected."
                )

            channel_id = next(
                iter(channel_ids),
                None
            )

            if channel_id is None:

                raise RuntimeError(
                    "Channel identity could not be verified."
                )

            existing_source = self.registry.get_source(
                source.id
            )

            if existing_source:

                if (
                    existing_source["channel_id"]
                    != channel_id
                ):

                    raise ValueError(
                        "Channel identity changed. "
                        "Use a new source ID."
                    )

            # Register source.

            self.registry.register_source(
                source_id=source.id,
                source_name=source.name,
                platform=source.platform,
                channel_id=channel_id
            )

            result.first_run = (
                not self.registry.is_initialized(
                    source.id
                )
            )

            use_baseline = (
                result.first_run
                and self.first_run_policy == "baseline"
            )

            # Prepare atomic video batch.

            batch = []

            video_statuses = {}

            video_lookup = {}

            for video in videos:

                reason = None

                if use_baseline:

                    status = "baseline"

                else:

                    eligible, reason = (
                        self.evaluate_video(
                            source,
                            video
                        )
                    )

                    status = (
                        "discovered"
                        if eligible
                        else "skipped"
                    )

                batch.append({

                    "video_id": video.video_id,

                    "platform": video.platform,

                    "title": video.title,

                    "video_url": video.video_url,

                    "duration_seconds": (
                        video.duration_seconds
                    ),

                    "published_at": video.published_at,

                    "status": status,

                    "error_message": reason

                })

                video_statuses[video.video_id] = status

                video_lookup[video.video_id] = video

            # Atomic database registration.

            transaction = self.registry.register_batch(
                source_id=source.id,
                videos=batch,
                initialize=result.first_run
            )

            result.known = len(
                transaction["known"]
            )

            # Calculate newly inserted statistics.

            for video_id in transaction["inserted"]:

                status = video_statuses[video_id]

                if status == "baseline":

                    result.baseline += 1

                else:

                    result.new += 1

                    if status == "discovered":

                        result.eligible += 1

                    elif status == "skipped":

                        result.skipped += 1

            # Re-evaluate temporarily skipped videos.

            if not use_baseline:

                for video_id in transaction["known"]:

                    video = video_lookup[video_id]

                    self.reevaluate_video(
                        source,
                        video,
                        result
                    )

            result.success = True

        except Exception as error:

            result.error = str(error)

            result.success = False

        return result

    # ==========================================
    # MULTIPLE SOURCE MONITORING
    # ==========================================

    def check_all(self, sources):

        results = []

        for source in sources:

            if not source.enabled:
                continue

            result = self.check_source(source)

            results.append(result)

        return results
