import re

from urllib.parse import urlparse, parse_qs

from pipeline.source_config import SourceConfigManager
from pipeline.source_registry import SourceRegistry


class PublishingAuthorization:

    VIDEO_ID_PATTERN = re.compile(
        r"^[A-Za-z0-9_-]{11}$"
    )

    def __init__(self, config):

        self.config = config
        settings = config.get(
            "source_monitor", {}
        )

        self.manager = SourceConfigManager(
            settings.get(
                "sources_file",
                "sources.yaml"
            )
        )

        self.registry = SourceRegistry(
            settings.get(
                "database_path",
                "database/source_registry.db"
            )
        )

    def extract_video_id(self, url):

        if not url:
            return None

        parsed = urlparse(url)

        if parsed.scheme != "https":
            return None

        hostname = parsed.hostname

        if hostname in {
            "youtube.com",
            "www.youtube.com",
            "m.youtube.com"
        }:

            if parsed.path == "/watch":

                video_id = parse_qs(
                    parsed.query
                ).get("v", [None])[0]

            else:

                parts = parsed.path.strip("/").split("/")

                if (
                    len(parts) == 2
                    and parts[0] in {"shorts", "live"}
                ):

                    video_id = parts[1]

                else:

                    return None

        elif hostname == "youtu.be":

            video_id = parsed.path.strip("/")

        else:

            return None

        if not video_id:

            return None

        if not self.VIDEO_ID_PATTERN.fullmatch(video_id):

            return None

        return video_id

    def verify(self, clip):

        from pipeline.local_source_policy import local_only, valid
        if local_only(self.config) or not clip.get("source_url"):
            import json
            from pipeline.publishing_queue import PublishingQueue
            p=self.config.get("publishing", {})
            if clip.get("source_url") or clip.get("channel_id")!=p.get("channel_id", "default"):
                return False, "Local source or destination mismatch."
            queue=PublishingQueue(p.get("database_path", "database/publishing_queue.db"))
            with queue.connect() as conn:
                r=conn.execute("SELECT * FROM local_source_receipts WHERE queue_id=?",(clip.get("id"),)).fetchone()
            if not r or r["channel_id"]!=clip.get("channel_id") or r["clip_hash"]!=clip.get("video_hash"):
                return False, "Local source receipt unavailable."
            try: ok=valid(json.loads(r["source_receipt"]))
            except (ValueError, TypeError): ok=False
            return (True,None) if ok else (False,"Invalid local source receipt.")
        video_id = self.extract_video_id(
            clip.get("source_url")
        )

        if not video_id:

            return False, (
                "Verified source video identity unavailable."
            )

        video = self.registry.get_video(
            video_id,
            "youtube"
        )

        if video is None:

            return False, (
                "Source video not registered."
            )

        sources = {
            source.id: source
            for source in self.manager.load()
        }

        source = sources.get(
            video["source_id"]
        )

        if source is None:

            return False, (
                "Source configuration unavailable."
            )

        if not source.enabled:

            return False, (
                "Source is disabled."
            )

        if not source.reuse_authorized:

            return False, (
                "Content reuse authorization unavailable."
            )

        registered_source = self.registry.get_source(
            source.id
        )

        if (
            registered_source is None
            or not source.channel_id
            or registered_source["channel_id"] != source.channel_id
        ):

            return False, (
                "Registered source identity mismatch."
            )

        if video["status"] != "processed":

            return False, (
                "Source processing is not complete."
            )

        return True, None