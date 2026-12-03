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
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.publishing_authorization import PublishingAuthorization
from pipeline.application_lock import ApplicationLock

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
        self.recovery = UploadRecoveryManager(

            database_path=self.queue.database_path,

            max_attempts=self.publishing_config.get(
                "max_upload_attempts", 5
            ),

            initial_delay=self.publishing_config.get(
                "retry_delay_seconds", 60
            ),

            max_delay=self.publishing_config.get(
                "max_retry_delay_seconds", 1800
            )
        )

        self.authorization = PublishingAuthorization(
            config
        )

        self.application_lock = ApplicationLock(

            self.publishing_config.get(
                "worker_lock",
                "database/publishing_worker.lock"
            )
        )
        self.initialize_logging()

    # =====================================
    # Logging
    # =====================================

    def initialize_logging(self):

        log_directory = Path(self.publishing_config.get("log_directory", "logs"))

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
                SELECT COALESCE(r.completed_at, q.updated_at) AS updated_at

                FROM publishing_queue AS q
                LEFT JOIN upload_recovery AS r ON r.queue_id = q.id

                WHERE q.status IN (
                    'uploaded',
                    'published'
                )

                AND q.channel_id = ?

                AND q.youtube_video_id IS NOT NULL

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

        # Prioritize interrupted uploads.

        recovery_jobs = self.recovery.get_states(
            state="retry_wait"
        )

        for job in recovery_jobs:

            queue_id = job["queue_id"]

            if not self.recovery.can_retry(queue_id):

                continue

            clip = self.queue.get_clip(queue_id)

            if clip is None:

                continue

            if clip["channel_id"] != self.channel_id:

                continue

            if clip["status"] not in {
                "uploading",
                "failed"
            }:

                continue

            if clip.get("youtube_video_id"):

                continue

            return clip

        # Otherwise select a new approved video.

        for clip in self.queue.get_clips(
            status="approved"
        ):

            if clip["channel_id"] != self.channel_id:

                continue

            if clip.get("youtube_video_id"):

                continue

            state = self.recovery.get_state(
                clip["id"]
            )

            if state is not None:

                continue

            return clip

        return None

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

        if not self.publishing_config.get(
            "enabled", False
        ):

            return "disabled"

        if not self.application_lock.acquire():

            return "worker_busy"

        try:

            if execute and self.publishing_config.get("auto_upload") is True:
                self.recovery.recover_interrupted(confirmed_worker_stopped=True)
                self.recovery.recover_orphaned_uploads(confirmed_worker_stopped=True)
            return self._process_once_locked(
                execute=execute
            )

        finally:

            self.application_lock.release()

    def _process_once_locked(self, execute=False):

        clip = self.get_next_clip()

        if clip is None:

            self.logger.info(
                "No eligible publishing jobs."
            )

            return "idle"

        queue_id = clip["id"]

        existing_state = self.recovery.get_state(
            queue_id
        )

        if existing_state and existing_state.get("stored_path"):
            clip = dict(clip, video_path=existing_state["stored_path"])

        allowed, reason = self.can_upload()

        if not allowed:

            self.logger.info(reason)

            return "cooldown"

        try:

            self.uploader.verify_file(clip)

            self.uploader.prepare_metadata(clip)

        except (OSError, ValueError, RuntimeError):

            self.logger.exception(
                "Clip verification failed."
            )

            return "invalid_clip"

        if not execute:

            self.logger.info(
                "DRY RUN — No video uploaded."
            )

            return "dry_run"

        if not self.publishing_config.get(
            "auto_upload", False
        ):

            return "disabled"

        if self.config.get("duplicates", {}).get("enabled", False) is True:
            from pipeline.duplicate_intelligence import DuplicateIndex
            try:
                index = DuplicateIndex(self.queue.database_path)
                # Index older records first; never silently bypass unreadable history.
                for previous in sorted(self.queue.get_clips(),key=lambda c:c["id"]):
                    if (previous["id"] < queue_id and previous["channel_id"] == self.channel_id
                            and previous["status"] != "rejected"):
                        archived = self.recovery.get_state(previous["id"])
                        if archived and archived.get("stored_path"):
                            previous = dict(previous, video_path=archived["stored_path"])
                        elif not Path(previous["video_path"]).is_file():
                            stored = self.storage.storage_directory / (previous["video_hash"] + Path(previous["video_path"]).suffix.lower())
                            previous = dict(previous, video_path=str(stored))
                        index.inspect(previous)
                assessment = index.inspect(clip)
                if assessment["matches"] and not assessment["reviewed"]:
                    self.logger.warning("Duplicate review required for queue ID %s", queue_id)
                    return "duplicate_review_required"
            except Exception:
                self.logger.exception("Duplicate assessment failed")
                return "duplicate_assessment_error"

        expected_channel = self.youtube_config.get(
            "expected_channel_id"
        )

        if not expected_channel:

            return "config_error"

        try:

            authorized, reason = (
                self.authorization.verify(clip)
            )

        except Exception:

            self.logger.exception(
                "Authorization verification failed."
            )

            return "authorization_error"

        if not authorized:

            self.logger.warning(reason)

            return "authorization_blocked"

        connection_status = self.connect_youtube()

        if connection_status != "connected":

            return connection_status

        try:

            stored_path = self.storage.store_video(

                clip["video_path"],

                expected_hash=clip["video_hash"]
            )

        except (OSError, RuntimeError):

            self.logger.exception(
                "Publishing storage error."
            )

            return "storage_error"

        upload_clip = dict(clip)

        upload_clip["video_path"] = str(
            stored_path
        )

        # Recheck authorization immediately
        # before starting the upload.

        authorized, reason = self.authorization.verify(
            clip
        )

        if not authorized:

            self.logger.warning(reason)

            return "authorization_blocked"

        try:

            recovery_state = self.recovery.begin_attempt(

                queue_id=queue_id,

                stored_path=stored_path,

                video_hash=clip["video_hash"],

                total_bytes=stored_path.stat().st_size,

                destination_channel_id=expected_channel
            )

        except Exception:

            self.logger.exception(
                "Unable to initialize persistent upload attempt."
            )

            return "recovery_error"

        def recheck_authorization():
            allowed, reason = self.authorization.verify(clip)
            if not allowed:
                raise RuntimeError("Source authorization revoked or unavailable.")

        try:

            result = self.uploader.upload(

                upload_clip,

                recovery_manager=self.recovery,

                recovery_state=recovery_state,
                authorization_check=recheck_authorization
            )

        except (Exception, KeyboardInterrupt) as error:

            current = self.recovery.get_state(
                queue_id
            )

            if isinstance(error, KeyboardInterrupt) and current["state"] in {"completed", "reconciliation_required"}:
                raise

            if current["state"] == "completed":

                return "uploaded"

            if current["state"] == "reconciliation_required":

                return "reconciliation_required"

            retryable = isinstance(
                error,
                self.NETWORK_ERRORS
            )

            if isinstance(error, HttpError):

                retryable = (
                    error.resp.status
                    in self.RETRYABLE_HTTP_ERRORS
                )

            if isinstance(error, KeyboardInterrupt):

                retryable = True

            state = self.recovery.record_failure(

                queue_id,

                error="Upload interrupted or unsuccessful.",

                retryable=retryable
            )

            self.logger.warning(
                "Upload recovery state: %s",
                state
            )

            if state == "failed":

                self.queue.mark_failed(

                    queue_id,

                    "Maximum upload attempts exhausted."
                )

            if isinstance(error, KeyboardInterrupt):

                raise

            return state

        self.logger.info(

            "Upload completed: %s",

            result["youtube_url"]
        )

        return "uploaded"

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
