import re

from dataclasses import dataclass, asdict

import yt_dlp


class VerificationError(Exception):

    def __init__(self, message, retryable=False):

        super().__init__(message)

        self.retryable = retryable


@dataclass
class VerifiedMetadata:

    video_id: str
    channel_id: str
    title: str
    duration_seconds: float
    video_url: str

    channel_name: str | None = None
    availability: str | None = None
    live_status: str | None = None

    def to_dict(self):

        return asdict(self)


class MetadataVerifier:

    VIDEO_ID_PATTERN = re.compile(
        r"^[A-Za-z0-9_-]{11}$"
    )

    RESTRICTED_AVAILABILITY = {
        "private",
        "subscriber_only",
        "premium_only",
        "needs_auth"
    }

    def __init__(
        self,
        timeout_seconds=60,
        discover_livestreams=False
    ):

        self.timeout_seconds = timeout_seconds

        self.discover_livestreams = (
            discover_livestreams
        )

    def extract_metadata(self, video_url):
        from pipeline.release_guard import require_legacy
        require_legacy()

        options = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            "socket_timeout": self.timeout_seconds,
            "retries": 0,
            "extractor_retries": 0
        }

        try:

            with yt_dlp.YoutubeDL(options) as ydl:

                info = ydl.extract_info(
                    video_url,
                    download=False
                )

        except Exception as error:
            from pipeline.source_errors import authentication_required
            if authentication_required(error):
                raise VerificationError("Source authentication required; resolve with authorized access before manually retrying.", retryable=False) from error

            raise VerificationError(
                f"Metadata retrieval failed: {error}",
                retryable=True
            ) from error

        if not isinstance(info, dict):

            raise VerificationError(
                "Invalid video metadata.",
                retryable=True
            )

        return info

    def verify(self, job, source):

        if not source.enabled:

            raise VerificationError(
                "Source is disabled."
            )

        if not source.reuse_authorized:

            raise VerificationError(
                "Content reuse authorization unavailable."
            )

        if not job["reuse_authorized"]:

            raise VerificationError(
                "Job is not authorized."
            )

        if source.id != job["source_id"]:

            raise VerificationError(
                "Source identity mismatch."
            )

        if source.platform != job["platform"]:

            raise VerificationError(
                "Source platform mismatch."
            )

        video_id = job["video_id"]

        if not self.VIDEO_ID_PATTERN.fullmatch(
            video_id
        ):

            raise VerificationError(
                "Invalid YouTube video ID."
            )

        # Construct a trusted canonical URL instead of
        # blindly downloading a URL from the database.

        video_url = (
            "https://www.youtube.com/watch?v="
            f"{video_id}"
        )

        info = self.extract_metadata(video_url)

        if info.get("id") != video_id:

            raise VerificationError(
                "Video identity mismatch."
            )

        channel_id = info.get("channel_id")

        if not channel_id:

            raise VerificationError(
                "Channel identity unavailable.",
                retryable=True
            )

        if channel_id != source.channel_id:

            raise VerificationError(
                "YouTube channel identity mismatch."
            )

        availability = info.get("availability")

        if availability in self.RESTRICTED_AVAILABILITY:

            raise VerificationError(
                f"Restricted availability: {availability}"
            )

        if availability not in {"public", "unlisted"}:

            raise VerificationError(
                "Video availability could not be verified.",
                retryable=True
            )

        live_status = info.get("live_status")

        if (
            info.get("is_live")
            or live_status in {
                "is_live",
                "is_upcoming",
                "post_live"
            }
        ):

            raise VerificationError(
                "Video is not ready for processing.",
                retryable=True
            )

        if (
            live_status == "was_live"
            and not self.discover_livestreams
        ):

            raise VerificationError(
                "Livestream archives are disabled."
            )

        duration = info.get("duration")

        if (
            not isinstance(duration, (int, float))
            or isinstance(duration, bool)
            or duration <= 0
        ):

            raise VerificationError(
                "Video duration unavailable.",
                retryable=True
            )

        if duration < source.min_duration_seconds:

            raise VerificationError(
                "Video below minimum duration."
            )

        if duration > source.max_duration_seconds:

            raise VerificationError(
                "Video exceeds maximum duration."
            )

        return VerifiedMetadata(

            video_id=video_id,

            channel_id=channel_id,

            title=info.get("title") or video_id,

            duration_seconds=duration,

            video_url=video_url,

            channel_name=info.get("channel"),

            availability=availability,

            live_status=live_status
        )