import time
import hashlib

from pathlib import Path

from googleapiclient.http import MediaFileUpload
from googleapiclient.errors import HttpError

from pipeline.youtube_auth import YouTubeAuth


class YouTubeUploader:

    CATEGORY_MAP = {
        "general": "22",
        "gaming": "20",
        "podcast": "22",
        "educational": "27",
        "interview": "22",
        "comedy": "23",
        "motivation": "22",
        "irl": "22"
    }

    RETRYABLE_ERRORS = {
        429, 500, 502, 503, 504
    }

    def __init__(self, config):

        self.config = config

        self.auth = YouTubeAuth(
            client_secrets=config.get(
                "client_secrets",
                "credentials/client_secrets.json"
            ),
            token_path=config.get(
                "token_path",
                "credentials/token.json"
            )
        )

        self.youtube = None
        self.channel = None

        self.chunk_size = (
            config.get("chunk_size_mb", 8)
            * 1024 * 1024
        )

        self.max_retries = config.get(
            "max_retries", 3
        )

    # =====================================
    # Connect to YouTube
    # =====================================

    def connect(self):

        self.youtube = self.auth.authenticate(
            interactive=False
        )

        self.channel = self.auth.get_channel_info(
            self.youtube
        )

        expected_channel = self.config.get(
            "expected_channel_id"
        )

        if (
            expected_channel
            and expected_channel != self.channel["channel_id"]
        ):

            raise RuntimeError(
                "Connected YouTube channel does not "
                "match the configured channel."
            )

        print(
            f"[YOUTUBE] Connected to: "
            f"{self.channel['title']}"
        )

        return self.channel

    # =====================================
    # File integrity verification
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

    def verify_file(self, clip):

        video_path = Path(
            clip["video_path"]
        ).resolve()

        if not video_path.is_file():

            raise FileNotFoundError(video_path)

        expected_hash = clip.get("video_hash")

        if expected_hash:

            actual_hash = self.calculate_hash(
                video_path
            )

            if actual_hash != expected_hash:

                raise RuntimeError(
                    "Video file has changed since "
                    "it was registered in the queue."
                )

        return video_path

    # =====================================
    # Prepare metadata
    # =====================================

    def prepare_metadata(self, clip):

        title = clip["title"].strip()[:100]

        if not title:
            raise ValueError("Video title is empty")

        description = (
            clip.get("description") or ""
        )

        hashtags = clip.get("hashtags") or []

        tags = []

        for hashtag in hashtags:

            tag = hashtag.lstrip("#").strip()

            if tag:

                candidate = tags + [tag]

                if len(",".join(candidate)) <= 400:

                    tags.append(tag)

        category = clip.get(
            "category", "general"
        )

        category_id = self.CATEGORY_MAP.get(
            category,
            self.config.get("category_id", "22")
        )

        made_for_kids = self.config.get(
            "made_for_kids"
        )

        if not isinstance(made_for_kids, bool):

            raise ValueError(
                "Configure made_for_kids explicitly "
                "before uploading."
            )

        return {

            "snippet": {

                "title": title,

                "description": description[:5000],

                "tags": tags,

                "categoryId": category_id

            },

            "status": {

                "privacyStatus": "private",

                "selfDeclaredMadeForKids": (
                    made_for_kids
                )

            }

        }

    # =====================================
    # Upload video
    # =====================================

    def upload(self, clip):

        if self.youtube is None:

            self.connect()

        video_path = self.verify_file(clip)

        body = self.prepare_metadata(clip)

        print("=" * 65)
        print("YOUTUBE VIDEO UPLOAD")
        print("=" * 65)

        print(f"Title: {body['snippet']['title']}")
        print(f"File: {video_path.name}")
        print("Privacy: private")

        file_size = (
            video_path.stat().st_size
            / (1024 * 1024)
        )

        print(f"File size: {file_size:.2f} MB")

        media = MediaFileUpload(

            str(video_path),

            mimetype="video/mp4",

            chunksize=self.chunk_size,

            resumable=True

        )

        request = self.youtube.videos().insert(

            part="snippet,status",

            body=body,

            media_body=media,

            notifySubscribers=False

        )

        response = None
        retries = 0

        start_time = time.perf_counter()

        while response is None:

            try:

                progress, response = (
                    request.next_chunk(
                        num_retries=0
                    )
                )

                retries = 0

                if progress:

                    percentage = int(
                        progress.progress() * 100
                    )

                    print(
                        f"[UPLOAD] {percentage}% completed"
                    )

            except HttpError as error:

                status = error.resp.status

                if (
                    status not in self.RETRYABLE_ERRORS
                    or retries >= self.max_retries
                ):

                    raise

                retries += 1

                delay = min(60, 2 ** retries)

                print(
                    f"[RETRY] HTTP {status}. "
                    f"Retrying in {delay}s"
                )

                time.sleep(delay)

        video_id = response["id"]

        elapsed = round(
            time.perf_counter() - start_time,
            2
        )

        result = {

            "youtube_video_id": video_id,

            "youtube_url": (
                f"https://www.youtube.com/watch?v={video_id}"
            ),

            "privacy_status": response.get(
                "status", {}
            ).get(
                "privacyStatus", "private"
            ),

            "upload_time": elapsed,

            "channel_id": self.channel["channel_id"]

        }

        print("\n[SUCCESS] Video uploaded")

        print(
            f"Video ID: {video_id}"
        )

        print(
            f"URL: {result['youtube_url']}"
        )

        print(
            f"Upload time: {elapsed}s"
        )

        return result