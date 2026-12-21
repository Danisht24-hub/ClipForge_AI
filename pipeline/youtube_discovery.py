from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse
import re
import logging

import yt_dlp

from pipeline.source_config import SourceConfig


@dataclass(frozen=True)
class DiscoveredVideo:

    source_id: str
    video_id: str
    title: str
    video_url: str

    platform: str = "youtube"

    channel_id: Optional[str] = None
    channel_name: Optional[str] = None

    duration_seconds: Optional[int] = None
    published_at: Optional[str] = None

    live_status: Optional[str] = None
    availability: Optional[str] = None

    is_live: bool = False
    was_live: bool = False
    is_short: Optional[bool] = None

    def to_dict(self):

        return asdict(self)


class YouTubeDiscoveryEngine:

    CHANNEL_ID_PATTERN = re.compile(
        r"^UC[A-Za-z0-9_-]{22}$"
    )

    VIDEO_ID_PATTERN = re.compile(
        r"^[A-Za-z0-9_-]{11}$"
    )

    def __init__(
        self,
        max_videos=15,
        request_timeout=30
    ):

        if type(max_videos) is not int or max_videos < 1:
            raise ValueError(
                "max_videos must be a positive integer."
            )

        if request_timeout <= 0:
            raise ValueError(
                "request_timeout must be positive."
            )

        self.max_videos = max_videos
        self.request_timeout = request_timeout

    # ==========================================
    # CHANNEL URL RESOLUTION
    # ==========================================

    def build_channel_url(
        self,
        source: SourceConfig,
        tab="videos"
    ):

        if tab not in ("videos", "shorts", "streams"):

            raise ValueError(
                f"Unsupported YouTube channel tab: {tab}"
            )

        if source.channel_id:

            if not self.CHANNEL_ID_PATTERN.fullmatch(
                source.channel_id
            ):

                raise ValueError(
                    f"Invalid YouTube channel ID: "
                    f"{source.channel_id}"
                )

            return (
                "https://www.youtube.com/channel/"
                f"{source.channel_id}/{tab}"
            )

        if not source.channel_url:

            raise ValueError(
                f"Source '{source.id}' has no channel URL."
            )

        parsed = urlparse(source.channel_url)

        allowed_hosts = {
            "youtube.com",
            "www.youtube.com",
            "m.youtube.com",
        }

        if (
            parsed.scheme != "https"
            or parsed.hostname not in allowed_hosts
        ):

            raise ValueError(
                "A valid HTTPS YouTube channel URL is required."
            )

        parts = [
            part
            for part in parsed.path.split("/")
            if part
        ]

        if not parts:

            raise ValueError(
                "YouTube channel URL is incomplete."
            )

        known_tabs = {
            "videos",
            "shorts",
            "streams",
            "featured",
            "playlists",
            "community",
            "about",
        }

        if parts[-1] in known_tabs:

            parts.pop()

        if not parts:

            raise ValueError(
                "Invalid channel URL."
            )

        valid_channel_path = (

            (
                len(parts) == 1
                and parts[0].startswith("@")
            )

            or

            (
                len(parts) == 2
                and parts[0] in {
                    "channel",
                    "c",
                    "user"
                }
            )

        )

        if not valid_channel_path:

            raise ValueError(
                "URL does not identify a YouTube channel."
            )

        channel_path = "/".join(parts)

        return (
            f"https://www.youtube.com/"
            f"{channel_path}/{tab}"
        )

    # ==========================================
    # PUBLICATION DATE PARSING
    # ==========================================

    @staticmethod
    def parse_publication_date(entry):

        timestamp = entry.get("release_timestamp")

        if timestamp is None:

            timestamp = entry.get("timestamp")

        if timestamp is not None:

            try:

                return datetime.fromtimestamp(
                    timestamp,
                    tz=timezone.utc
                ).isoformat()

            except (
                ValueError,
                TypeError,
                OverflowError,
                OSError
            ):

                pass

        upload_date = entry.get("upload_date")

        if upload_date:

            try:

                return datetime.strptime(
                    upload_date,
                    "%Y%m%d"
                ).date().isoformat()

            except (ValueError, TypeError):

                pass

        return None

    # ==========================================
    # METADATA EXTRACTION
    # ==========================================

    def _extract_tab(self, channel_url):
        from pipeline.release_guard import require_legacy
        require_legacy()

        options = {

            "quiet": True,

            "no_warnings": True,

            "skip_download": True,

            "extract_flat": "in_playlist",

            "playlistend": self.max_videos,

            "socket_timeout": self.request_timeout,

            "retries": 0,

            "extractor_retries": 0,

            "ignoreerrors": False,

        }

        with yt_dlp.YoutubeDL(options) as downloader:

            information = downloader.extract_info(
                channel_url,
                download=False
            )

        if not isinstance(information, dict):

            raise RuntimeError(
                "YouTube returned no channel information."
            )

        if information.get("entries") is None:

            raise RuntimeError(
                "YouTube returned no playlist entries."
            )

        return information

    # ==========================================
    # METADATA NORMALIZATION
    # ==========================================

    def _normalize_video(
        self,
        source,
        entry,
        channel_information,
        tab
    ):

        if not isinstance(entry, dict):

            raise RuntimeError(
                "YouTube returned an incomplete video entry."
            )

        video_id = entry.get("id")

        if not isinstance(video_id, str):

            raise RuntimeError(
                "Discovered video has no valid ID."
            )

        if not self.VIDEO_ID_PATTERN.fullmatch(video_id):

            raise RuntimeError(
                f"Invalid YouTube video ID: {video_id}"
            )

        duration = entry.get("duration")

        if isinstance(duration, (int, float)):

            duration = int(duration)

        else:

            duration = None

        live_status = entry.get("live_status")

        is_live = bool(
            entry.get("is_live")
            or live_status == "is_live"
        )

        was_live = bool(
            entry.get("was_live")
            or live_status in {
                "was_live",
                "post_live"
            }
        )

        return DiscoveredVideo(

            source_id=source.id,

            video_id=video_id,

            title=(
                entry.get("title")
                or "Untitled Video"
            ),

            video_url=(
                "https://www.youtube.com/watch"
                f"?v={video_id}"
            ),

            channel_id=(
                entry.get("channel_id")
                or channel_information.get("channel_id")
                or source.channel_id
            ),

            channel_name=(
                entry.get("channel")
                or channel_information.get("channel")
                or source.name
            ),

            duration_seconds=duration,

            published_at=self.parse_publication_date(
                entry
            ),

            live_status=live_status,

            availability=entry.get("availability"),

            is_live=is_live,

            was_live=was_live,

            is_short=(tab == "shorts"),

        )

    # ==========================================
    # MAIN DISCOVERY METHOD
    # ==========================================

    def discover(
        self,
        source: SourceConfig,
        discover_videos=True,
        discover_shorts=False,
        discover_livestreams=False
    ):

        source.validate()

        if not source.enabled:

            raise ValueError(
                f"Source '{source.id}' is disabled."
            )

        tabs = []

        if discover_videos:

            tabs.append("videos")

        if discover_shorts:

            tabs.append("shorts")

        if discover_livestreams:

            tabs.append("streams")

        if not tabs:

            return []

        discovered = {}
        missing = []
        rejected = 0
        identities = {source.channel_id} if source.channel_id else set()
        for tab in tabs:
            channel_url = self.build_channel_url(source, tab)
            print(f"Checking YouTube source: {source.name} [{tab}]")
            try:
                information = self._extract_tab(channel_url)
            except (RuntimeError, yt_dlp.utils.DownloadError) as exc:
                # Some channels have no streams/shorts tab. Only this explicit
                # condition is recoverable. Network, login and quota errors
                # must retain the normal failure and backoff behavior.
                text = str(exc).lower()
                if not re.search(r"channel (?:does not|doesn't) have (?:a |an )?(?:videos|shorts|streams|live) tab", text):
                    raise
                missing.append(tab)
                logging.getLogger(__name__).info("Source tab absent: %s", tab)
                continue
            identity = information.get('channel_id')
            if identity:
                identities.add(identity)
            if len(identities) > 1:
                raise ValueError('Source channel identity mismatch.')
            for entry in information["entries"]:
                if isinstance(entry, dict) and entry.get('channel_id'):
                    identities.add(entry['channel_id'])
                    if len(identities) > 1:
                        raise ValueError('Source channel identity mismatch.')
                if (not isinstance(entry, dict) or not isinstance(entry.get('id'), str)
                        or not self.VIDEO_ID_PATTERN.fullmatch(entry['id'])):
                    rejected += 1
                    continue
                video = self._normalize_video(source, entry, information, tab)
                if video.video_id not in discovered or tab != "videos":
                    discovered[video.video_id] = video
        if not discovered and missing:
            raise RuntimeError('Requested source tab unavailable. Check configured video types.')
        if rejected:
            if not discovered:
                raise RuntimeError('YouTube returned no valid video entries.')
            logging.getLogger(__name__).warning('Skipped %d incomplete source entries', rejected)
        return list(discovered.values())
