import json
from pathlib import Path

import yt_dlp


class VideoIngestion:

    def __init__(self, config):

        self.config = config

        self.download_directory = Path(
            config.get(
                "download_directory",
                "data/raw"
            )
        ).resolve()

        self.download_directory.mkdir(
            parents=True,
            exist_ok=True
        )

    # ----------------------------------
    # Validate local video
    # ----------------------------------

    @staticmethod
    def validate_local_video(video_path):

        video_path = Path(video_path).resolve()

        if not video_path.is_file():
            raise FileNotFoundError(video_path)

        if video_path.suffix.lower() not in {
            ".mp4",
            ".mkv",
            ".mov",
            ".webm",
            ".avi",
            ".m4v"
        }:

            raise ValueError(
                "Unsupported video format"
            )

        return video_path

    # ----------------------------------
    # Extract source information
    # ----------------------------------

    def get_video_info(self, url):

        options = {
            "quiet": True,
            "skip_download": True,
            "noplaylist": True
        }

        with yt_dlp.YoutubeDL(options) as ydl:

            info = ydl.extract_info(
                url,
                download=False
            )

        return {

            "id": info.get("id"),

            "title": info.get("title"),

            "uploader": info.get("uploader"),

            "channel": info.get("channel"),

            "duration": info.get("duration"),

            "description": info.get("description"),

            "upload_date": info.get("upload_date"),

            "source_url": info.get(
                "webpage_url", url
            ),

            "is_live": info.get("is_live", False),

            "live_status": info.get("live_status")
        }

    # ----------------------------------
    # Download video
    # ----------------------------------

    def download(self, url):

        resolution = self.config.get(
            "preferred_resolution", 1080
        )

        source_info = self.get_video_info(url)

        if source_info["is_live"]:

            raise ValueError(
                "Active livestream detected. "
                "Live recording is not supported yet."
            )

        print(
            f"[INFO] Title: "
            f"{source_info['title']}"
        )

        print(
            f"[INFO] Source: "
            f"{source_info['uploader']}"
        )

        print(
            f"[INFO] Duration: "
            f"{source_info['duration']} seconds"
        )

        options = {

            "format": (
                f"bv*[height<={resolution}][ext=mp4]"
                "+ba[ext=m4a]"
                f"/b[height<={resolution}][ext=mp4]"
                f"/b[height<={resolution}]"
            ),

            "merge_output_format": "mp4",

            "outtmpl": str(
                self.download_directory
                / "%(id)s.%(ext)s"
            ),

            "noplaylist": True,

            "restrictfilenames": self.config.get(
                "restrict_filenames", True
            ),

            "retries": self.config.get(
                "retries", 3
            ),

            "concurrent_fragment_downloads":
                self.config.get(
                    "concurrent_fragments", 4
                ),

            "writesubtitles": self.config.get(
                "download_subtitles", False
            ),

            "writethumbnail": self.config.get(
                "download_thumbnail", False
            )
        }

        final_paths = []

        def capture_path(data):
            if data.get("status") == "finished":
                path = data.get(
                    "info_dict", {}
                ).get("filepath")

                if path:
                    final_paths.append(Path(path))

        options["postprocessor_hooks"] = [
            capture_path
        ]

        print("[INFO] Starting video download...")

        with yt_dlp.YoutubeDL(options) as ydl:

            info = ydl.extract_info(
                url,
                download=True
            )

            prepared_path = Path(
                ydl.prepare_filename(info)
            )

        candidates = [

            *reversed(final_paths),

            self.download_directory
            / f"{info['id']}.mp4",

            prepared_path
        ]

        video_path = next(
            (
                path.resolve()
                for path in candidates
                if path.is_file()
                and path.suffix.lower() in {
                    ".mp4", ".mkv", ".webm", ".mov"
                }
            ),
            None
        )

        if video_path is None:

            raise RuntimeError(
                "Downloaded video file not found"
            )

        source_info["local_path"] = str(video_path)

        if self.config.get(
            "save_source_metadata", True
        ):

            metadata_path = video_path.with_suffix(
                ".source.json"
            )

            metadata_path.write_text(

                json.dumps(
                    source_info,
                    indent=4,
                    ensure_ascii=False
                ),

                encoding="utf-8"
            )

            print(
                f"[SUCCESS] Source metadata saved: "
                f"{metadata_path}"
            )

        print(
            f"[SUCCESS] Video downloaded: "
            f"{video_path}"
        )

        return video_path, source_info
    