import time
import logging
import socket
import httplib2
import requests

from pathlib import Path
from datetime import datetime, timezone, timedelta

from googleapiclient.errors import HttpError
from google.auth.exceptions import TransportError, RefreshError

from pipeline.publishing_queue import PublishingQueue
from pipeline.publishing_storage import PublishingStorage
from pipeline.youtube_uploader import YouTubeUploader
from pipeline.network_manager import NetworkManager


class PublishingWorker:

    RETRYABLE_HTTP_ERRORS = {
        429, 500, 502, 503, 504
    }

    NETWORK_ERRORS = (
        socket.gaierror,
        TimeoutError,
        ConnectionError,
        httplib2.error.ServerNotFoundError,
        requests.exceptions.ConnectionError,
        requests.exceptions.Timeout,
        TransportError
    )

    # =====================================
    # Initialization
    # =====================================

    def __init__(self, config):

        self.config = config

        self.publishing_config = config.get(
            "publishing", {}
        )

        self.youtube_config = config.get(
            "youtube", {}
        )

        self.network_config = config.get(
            "network", {}
        )

        self.queue = PublishingQueue(
            self.publishing_config.get(
                "database_path",
                "database/publishing_queue.db"
            )
        )

        self.storage = PublishingStorage(
            self.publishing_config.get(
                "storage_directory",
                "output/publishing_store"
            )
        )

        self.uploader = YouTubeUploader(
            self.youtube_config
        )

        self.network = NetworkManager(
            self.network_config
        )

        self.channel_id = self.publishing_config.get(
            "channel_id", "default"
        )

        self.check_interval = int(
            self.publishing_config.get(
                "check_interval_seconds", 60
            )
        )

        self.max_uploads_per_day = int(
            self.publishing_config.get(
                "max_uploads_per_day", 3
            )
        )

        self.upload_interval_hours = float(
            self.publishing_config.get(
                "upload_interval_hours", 4
            )
        )

        self.initial_retry_delay = int(
            self.network_config.get(
                "initial_delay", 15
            )
        )

        self.max_retry_delay = int(
            self.network_config.get(
                "max_delay", 300
            )
        )

        self.initialize_logging()

    # =====================================
    # Logging
    # =====================================

    def initialize_logging(self):

        log_directory = Path("logs")

        log_directory.mkdir(
            parents=True,
            exist_ok=True
        )

        self.logger = logging.getLogger(
            "ClipForgePublishingWorker"
        )

        self.logger.setLevel(logging.INFO)

        if not self.logger.handlers:

            formatter = logging.Formatter(
                "%(asctime)s | %(levelname)s | %(message)s"
            )

            file_handler = logging.FileHandler(
                log_directory / "publishing_worker.log",
                encoding="utf-8"
            )

            file_handler.setFormatter(formatter)

            console_handler = logging.StreamHandler()

            console_handler.setFormatter(formatter)

            self.logger.addHandler(file_handler)

            self.logger.addHandler(console_handler)

            self.logger.propagate = False

    # =====================================
    # Upload history
    # =====================================

    def get_upload_history(self):

        with self.queue.connect() as connection:

            rows = connection.execute("""
                SELECT updated_at

                FROM publishing_queue

                WHERE status IN (
                    'uploaded',
                    'published'
                )

                AND channel_id = ?

                AND youtube_video_id IS NOT NULL

                ORDER BY updated_at DESC
            """, (
                self.channel_id,
            )).fetchall()

        return [
            datetime.fromisoformat(row["updated_at"])
            for row in rows
        ]

    # =====================================
    # Upload limits
    # =====================================

    def can_upload(self):

        now = datetime.now(timezone.utc)

        history = self.get_upload_history()

        cutoff = now - timedelta(hours=24)

        recent_uploads = [
            timestamp
            for timestamp in history
            if timestamp >= cutoff
        ]

        if len(recent_uploads) >= self.max_uploads_per_day:

            return False, "Daily upload limit reached"

        if history:

            elapsed = now - history[0]

            required_interval = timedelta(
                hours=self.upload_interval_hours
            )

            if elapsed < required_interval:

                remaining = required_interval - elapsed

                return False, (
                    f"Upload cooldown active. "
                    f"Remaining: {remaining}"
                )

        return True, "Upload allowed"

    # =====================================
    # Find next approved clip
    # =====================================

    def get_next_clip(self):

        clips = self.queue.get_clips(
            status="approved"
        )

        clips = [
            clip
            for clip in clips
            if clip["channel_id"] == self.channel_id
            and not clip.get("youtube_video_id")
        ]

        if not clips:

            return None

        return clips[0]

    # =====================================
    # Check network
    # =====================================

    def check_network(self):

        if not self.network_config.get(
            "enabled", True
        ):

            return True

        result = self.network.check_connection()

        if result["connected"]:

            self.logger.info(
                "Network connectivity verified"
            )

            return True

        unavailable = [
            host
            for host, available in result["hosts"].items()
            if not available
        ]

        self.logger.warning(
            "Network unavailable: %s",
            ", ".join(unavailable)
        )

        return False

    # =====================================
    # Connect to YouTube safely
    # =====================================

    def connect_youtube(self):

        if not self.check_network():

            return "network_error"

        try:

            self.uploader.connect()

            return "connected"

        except self.NETWORK_ERRORS as error:

            self.logger.warning(
                "Temporary connection failure: %s",
                error
            )

            return "network_error"

        except RefreshError as error:

            self.logger.error(
                "OAuth authorization failed: %s",
                error
            )

            self.logger.error(
                "Run test_youtube_auth.py to check "
                "authorization."
            )

            return "auth_error"

        except HttpError as error:

            status = error.resp.status

            if status in self.RETRYABLE_HTTP_ERRORS:

                self.logger.warning(
                    "Temporary Google API error: HTTP %s",
                    status
                )

                return "network_error"

            self.logger.error(
                "YouTube API rejected the request: HTTP %s",
                status
            )

            return "api_error"

    # =====================================
    # Process one video
    # =====================================

    def process_once(self, execute=False):

        self.logger.info(
            "Checking publishing queue"
        )

        if not self.publishing_config.get(
            "enabled", False
        ):

            self.logger.info(
                "Publishing queue disabled"
            )

            return "disabled"

        clip = self.get_next_clip()

        if clip is None:

            self.logger.info(
                "No approved videos available"
            )

            return "idle"

        self.logger.info(
            "Selected queue ID %s: %s",
            clip["id"],
            clip["title"]
        )

        allowed, reason = self.can_upload()

        self.logger.info(reason)

        if not allowed:

            return "cooldown"

        # ---------------------------------
        # Verify file and metadata
        # ---------------------------------

        try:

            self.uploader.verify_file(clip)

            self.uploader.prepare_metadata(clip)

        except (OSError, ValueError, RuntimeError) as error:

            self.logger.error(
                "Clip verification failed: %s",
                error
            )

            return "invalid_clip"

        # ---------------------------------
        # Dry run
        # ---------------------------------

        if not execute:

            self.logger.info(
                "DRY RUN — No video uploaded"
            )

            return "dry_run"

        # ---------------------------------
        # Check upload permissions
        # ---------------------------------

        if not self.publishing_config.get(
            "auto_upload", False
        ):

            self.logger.warning(
                "Automatic uploading disabled"
            )

            return "disabled"

        if not self.youtube_config.get(
            "expected_channel_id"
        ):

            self.logger.error(
                "Configure expected_channel_id "
                "before automatic uploading."
            )

            return "config_error"

        # ---------------------------------
        # Connect before claiming the job
        # ---------------------------------

        connection_status = self.connect_youtube()

        if connection_status != "connected":

            return connection_status

        # ---------------------------------
        # Archive the video
        # ---------------------------------

        try:

            stored_path = self.storage.store_video(
                clip["video_path"],
                expected_hash=clip["video_hash"]
            )

        except (OSError, RuntimeError) as error:

            self.logger.error(
                "Publishing storage error: %s",
                error
            )

            return "storage_error"

        upload_clip = dict(clip)

        upload_clip["video_path"] = str(
            stored_path
        )

        # ---------------------------------
        # Reserve database record
        # ---------------------------------

        if not self.queue.mark_uploading(
            clip["id"]
        ):

            self.logger.warning(
                "Unable to reserve queue ID %s",
                clip["id"]
            )

            return "reservation_failed"

        self.logger.info(
            "Uploading queue ID %s",
            clip["id"]
        )

        # ---------------------------------
        # Upload
        # ---------------------------------

        try:

            result = self.uploader.upload(
                upload_clip
            )

        except Exception as error:

            self.queue.mark_failed(
                clip["id"],
                str(error)
            )

            self.logger.exception(
                "Upload failed for queue ID %s",
                clip["id"]
            )

            self.logger.warning(
                "Upload outcome may require verification. "
                "Automatic retry disabled to avoid duplicates."
            )

            return "upload_failed"

        # ---------------------------------
        # Save successful upload
        # ---------------------------------

        self.logger.info(
            "YouTube returned video ID: %s",
            result["youtube_video_id"]
        )

        saved = self.queue.mark_uploaded(
            clip["id"],
            result["youtube_video_id"],
            result["youtube_url"]
        )

        if not saved:

            self.logger.critical(
                "Upload succeeded but database update failed. "
                "Video ID: %s",
                result["youtube_video_id"]
            )

            raise RuntimeError(
                "Manual upload reconciliation required."
            )

        self.logger.info(
            "Upload completed: %s",
            result["youtube_url"]
        )

        return "uploaded"

    # =====================================
    # Continuous worker
    # =====================================

    def run_continuously(self, execute=False):

        self.logger.info(
            "Publishing worker started"
        )

        self.logger.info(
            "Check interval: %s seconds",
            self.check_interval
        )

        retry_delay = self.initial_retry_delay

        try:

            while True:

                result = self.process_once(
                    execute=execute
                )

                if result == "network_error":

                    self.logger.warning(
                        "Network error. Retrying in %s seconds",
                        retry_delay
                    )

                    time.sleep(retry_delay)

                    retry_delay = min(
                        retry_delay * 2,
                        self.max_retry_delay
                    )

                    continue

                # Successful connection or normal idle state
                # resets the exponential backoff.

                retry_delay = self.initial_retry_delay

                if result in {
                    "auth_error",
                    "api_error",
                    "config_error"
                }:

                    self.logger.error(
                        "Worker paused due to %s",
                        result
                    )

                    break

                if result in {
                    "invalid_clip",
                    "storage_error"
                }:

                    self.logger.error(
                        "Selected clip requires attention. "
                        "Worker paused."
                    )

                    break

                time.sleep(
                    self.check_interval
                )

        except KeyboardInterrupt:

            self.logger.info(
                "Publishing worker stopped"
            )

        except Exception:

            self.logger.exception(
                "Worker stopped because of an unexpected error"
            )

            raise