import json
import time
import threading
import logging
import socket
import sqlite3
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
from pipeline.oauth_errors import ConnectionBackoff, classify, MESSAGES, worker_status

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

        from pipeline.privacy_consent import require
        require(config)
        from pipeline.channel_lifecycle import resolve_config_paths
        self._config_root = Path.cwd().resolve()
        config = resolve_config_paths(self._config_root, config)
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

        from pipeline.automation_policy import publishing_privacy
        from pipeline.lifecycle import schedule_enabled
        # A cleanup-only service may run with public mode paused; it has no upload permission.
        self.upload_privacy = publishing_privacy(config) if self.publishing_config.get('auto_upload') is True else 'private'
        self.schedule = schedule_enabled(config) if self.publishing_config.get('auto_upload') is True else False
        if self.schedule: self.upload_privacy = "private"
        self.last_cleanup = 0
        self.last_playlist_check = None
        self.last_schedule_check = None
        self.uploader = YouTubeUploader(
            dict(self.youtube_config, _authorized_upload_privacy=self.upload_privacy, _authorized_schedule=self.schedule)
        )

        self.network = NetworkManager(
            self.network_config
        )

        self.channel_id = self.publishing_config.get(
            "channel_id", "default"
        )
        self.stop_event = threading.Event()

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

        if self.schedule:
            from pipeline.lifecycle import scheduled_upload_limits
            self.max_uploads_per_day, minutes = scheduled_upload_limits(config)
            self.upload_interval_hours = minutes / 60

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

        log_directory = Path(self.publishing_config.get("log_directory", "logs")).resolve()

        log_directory.mkdir(
            parents=True,
            exist_ok=True
        )

        logger_name = f"ClipForgePublishingWorker.{self.channel_id}.{abs(hash(str(log_directory)))}"
        self.logger = logging.getLogger(logger_name)

        self.logger.setLevel(logging.INFO)

        log_file = str((log_directory / "publishing_worker.log").resolve())
        if not any(isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", None) == log_file for h in self.logger.handlers):

            formatter = logging.Formatter(
                "%(asctime)s | %(levelname)s | %(message)s"
            )

            file_handler = logging.FileHandler(
                log_file,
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

        from pipeline.lifecycle import upload_budget
        return upload_budget(self.get_upload_history(),self.max_uploads_per_day,self.upload_interval_hours*60)

    # =====================================
    # Find next approved clip
    # =====================================

    def _flow_deferred(self, queue_id):
        return time.monotonic() < getattr(self, '_flow_holds', {}).get(queue_id, 0)

    def _defer_flow_clip(self, queue_id, reason):
        holds=getattr(self,'_flow_holds',{})
        holds[queue_id]=time.monotonic()+900
        self._flow_holds={k:v for k,v in holds.items() if v>time.monotonic()}
        self.logger.warning('Flow publishing: %s — queue #%s deferred 15 min; other eligible clips can continue',reason,queue_id)

    def get_next_clip(self):

        from pipeline.intelligent_editing import eligible
        # Prioritize interrupted uploads only when they pass the current gate.

        recovery_jobs = self.recovery.get_states(
            state="retry_wait"
        )

        for job in recovery_jobs:

            queue_id = job["queue_id"]
            if self._flow_deferred(queue_id): continue

            if job.get("privacy_status", "private") != self.upload_privacy or bool(job.get("publish_at")) != self.schedule:
                self.logger.warning("Queue ID %s has a pending upload in a different visibility mode; reconcile it before resuming.", queue_id)
                continue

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

            if not eligible(self.config,clip):
                self._defer_flow_clip(queue_id,"editing_evidence_hold")
                continue
            return clip

        # A held duplicate must not block all independent clips behind it.
        held=set()
        if self.config.get('duplicates',{}).get('enabled') is True:
            from pipeline.duplicate_intelligence import DuplicateIndex
            held={r['queue_id'] for r in DuplicateIndex(self.queue.database_path).list() if r['matches'] and not r['reviewed']}

        # Otherwise select a new approved video.
        self._has_held_duplicate=False
        for clip in self.queue.get_clips(
            status="approved"
        ):

            if clip["channel_id"] != self.channel_id:

                continue

            if clip.get("youtube_video_id"):

                continue

            if self.config.get("automation_policy",{}).get("enabled") is True:
                from pipeline.automation_policy import limits
                lo,_=limits(self.config)
                if float(clip.get("duration") or 0)<lo:
                    continue  # keep the old item visible for review, but do not upload it

            if self._flow_deferred(clip['id']): continue
            if clip['id'] in held:
                self._has_held_duplicate=True
                continue
            state = self.recovery.get_state(
                clip["id"]
            )

            if state is not None:

                continue

            if not eligible(self.config,clip):
                self._defer_flow_clip(clip["id"],"editing_evidence_hold")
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

    def _connection_key(self):
        path = Path(self.youtube_config.get('token_path','credentials/token.json'))
        try:
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        except OSError:
            stamp = None
        return (str(path), self.youtube_config.get('expected_channel_id'), stamp)

    def _read_live_config(self, path):
        """Use the same base and portable path mapping as worker startup."""
        import yaml
        from pipeline.channel_lifecycle import resolve_config_paths
        raw = yaml.safe_load(path.read_text(encoding='utf-8-sig'))
        if not isinstance(raw, dict):
            raise ValueError('Invalid live configuration')
        return resolve_config_paths(getattr(self, '_config_root', Path.cwd()), raw)

    def connect_youtube(self):
        # This gate also runs for remote cleanup, which can precede upload-gate checks.
        from pipeline.privacy_consent import allowed
        cfg=getattr(self,'config',{})
        if not allowed(cfg): return 'auth_error'
        path=getattr(self,'live_config_path',None)
        if path is not None:
            import yaml
            try:
                live=self._read_live_config(path)
                if not allowed(live): return 'auth_error'
                if any(live.get('youtube',{}).get(k)!=cfg.get('youtube',{}).get(k) for k in ('expected_channel_id','token_path','client_secrets')): return 'auth_error'
            except (OSError,ValueError,TypeError,AttributeError,RuntimeError,yaml.YAMLError): return 'auth_error'
        # This gate runs before reserving new uploads and also for remote cleanup.
        # Local review and local retention remain independent of authentication.
        if not hasattr(self, '_connection_backoff'):
            self._connection_backoff = ConnectionBackoff()
        gate = self._connection_backoff
        key = self._connection_key()
        pending = gate.pending(key, time.monotonic())
        if pending:
            return worker_status(pending)
        if not self.check_network():
            state = 'network_error'
        else:
            try:
                self.uploader.connect()
            except (self.NETWORK_ERRORS + (RefreshError, HttpError, RuntimeError, OSError, ValueError)) as error:
                state = classify(error)
            else:
                gate.clear()
                return 'connected'
        # Re-read token file identity in case a successful refresh was saved
        # just before the channel-info API call failed.
        delay = gate.fail(self._connection_key(), state, time.monotonic())
        self.logger.warning('YouTube connection %s: %s Next connection attempt in %s seconds.',state,MESSAGES[state],delay)
        return worker_status(state)

    # =====================================
    # Process one video
    # =====================================

    def refresh_upload_gate(self):
        path=getattr(self,'live_config_path',None)
        from pipeline.privacy_consent import allowed
        from pipeline.local_source_policy import local_only
        cfg=getattr(self,'config',{})
        self.gate_reason = None

        def refuse(reason):
            self.gate_reason = reason
            return False

        if not allowed(cfg):
            return refuse('privacy')
        if path is None:
            return True
        import yaml
        try:
            current = self._read_live_config(path)
            if not allowed(current):
                return refuse('privacy')
            if local_only(current) != local_only(cfg):
                return refuse('source_policy')
            for group, keys in (
                ('youtube', ('token_path', 'client_secrets', 'expected_channel_id')),
                ('publishing', ('database_path', 'worker_lock', 'storage_directory', 'channel_id')),
                ('source_monitor', ('database_path', 'sources_file')),
                ('processing', ('database_path', 'workspace_directory')),
            ):
                if any(current.get(group, {}).get(k) != cfg.get(group, {}).get(k) for k in keys):
                    return refuse(group)
            pub = current.get('publishing', {})
            if pub.get('auto_upload') is not True or pub.get('enabled') is not True:
                return refuse('disabled')
            from pipeline.automation_policy import publishing_privacy
            from pipeline.lifecycle import schedule_enabled
            if schedule_enabled(current) != self.schedule:
                return refuse('schedule')
            if ('private' if self.schedule else publishing_privacy(current)) != self.upload_privacy:
                return refuse('visibility')
            if cfg.get('editing_v12', {}).get('enabled') is True or current.get('editing_v12', {}).get('enabled') is True:
                paused = current.get('editing_v12', {}).get('pause_uploads', True) is not False
                self.config.setdefault('editing_v12', {})['pause_uploads'] = paused
                if paused:
                    return refuse('paused')
            return True
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError, yaml.YAMLError):
            return refuse('invalid_config')

    def review_pending_locally(self):
        """Local-only quality review. Upload permission is deliberately separate."""
        cfg=self.config
        path=getattr(self,'live_config_path',None)
        if path is not None:
            import yaml
            try:
                live=self._read_live_config(path)
                from pipeline.privacy_consent import allowed
                from pipeline.local_source_policy import local_only
                if not allowed(live) or not allowed(cfg) or local_only(live) != local_only(cfg):
                    return 0
                # Do not review into a stale queue or using changed source identity.
                for section,keys in (
                    ('publishing',('database_path','channel_id','worker_lock','enabled')),
                    ('processing',('database_path','workspace_directory')),
                    ('source_monitor',('database_path','sources_file')),
                    ('youtube',('expected_channel_id',)),
                ):
                    if any(live.get(section,{}).get(k)!=cfg.get(section,{}).get(k) for k in keys):
                        return 0
                cfg=live
            except (OSError,ValueError,TypeError,AttributeError,RuntimeError,yaml.YAMLError):
                return 0
        if cfg.get('publishing',{}).get('enabled') is not True:
            return 0
        from pipeline.local_source_policy import local_only
        if local_only(cfg): return 0
        from pipeline.backlog_quality import promote_pending
        return promote_pending(cfg,self.queue,self.recovery,self.logger)

    def process_once(self, execute=False, maintenance=False):

        if not self.publishing_config.get(
            "enabled", False
        ):

            return "disabled"

        if not self.application_lock.acquire():

            return "worker_busy"

        try:

            if execute or maintenance:
                from pipeline.api_data_retention import expire_settled_public_uploads
                try:
                    expiry = expire_settled_public_uploads(self._config_root, self.config)
                except (ValueError, RuntimeError, OSError, sqlite3.Error):
                    self.logger.warning('API metadata maintenance could not verify safe expiry; publishing held')
                    return 'api_retention_hold'
                if expiry['held']:
                    self.logger.warning('API metadata review required (%s records); publishing held', expiry['held'])
                    return 'api_retention_hold'
                self.cleanup_media()
            if maintenance and not execute:
                return 'maintenance_only'
            if execute:
                # Review before checking the upload gate; no remote calls, no slot
                # reservations and no recovery-state changes in this step.
                try:
                    self.review_pending_locally()
                except Exception:
                    self.logger.exception('Local review failed safely; unresolved clips retained')
            if execute and not self.refresh_upload_gate():
                self.logger.info('Flow publishing: editing_review_pause %s', getattr(self,'gate_reason',None) or 'unknown')
                return "editing_review_pause"
            if execute and self.publishing_config.get("auto_upload") is True and not (self.config.get("editing_v12",{}).get("enabled") and self.config["editing_v12"].get("pause_uploads",True)):
                self.recovery.recover_interrupted(confirmed_worker_stopped=True)
                self.recovery.recover_orphaned_uploads(confirmed_worker_stopped=True)
            self._flow_selected=None
            result=self._process_once_locked(execute=execute)
            if execute:
                if result in {'invalid_clip','authorization_blocked','authorization_error','duplicate_assessment_error','duplicate_review_required','recovery_error','reconciliation_required','storage_error'} and self._flow_selected is not None:
                    self._defer_flow_clip(self._flow_selected,result)
                elif result not in ('idle','uploaded','dry_run'):
                    self.logger.info('Flow publishing: %s',result)
            return result

        finally:

            self.application_lock.release()

    def _process_once_locked(self, execute=False):

        opts=self.config.get('editing_v12',{})
        if opts.get('enabled') is True and opts.get('pause_uploads',True):
            return 'editing_review_pause'
        if execute and self.publishing_config.get('auto_upload') is True:
            channel=self.youtube_config.get('expected_channel_id')
            if any(r.get('visibility_hold') and r.get('destination_channel_id')==channel for r in self.recovery.get_states('completed')):
                from pipeline.lifecycle import verify_visibility_holds
                connection=self.connect_youtube()
                if connection!='connected': return connection
                try:
                    if not verify_visibility_holds(self.uploader.youtube,self.recovery,channel):
                        return 'visibility_mismatch'
                except Exception:
                    self.logger.warning('Cannot confirm prior unexpected visibility; safety hold retained',exc_info=True)
                    return 'api_error'
        if self.schedule:
            if execute and self.publishing_config.get("auto_upload") is True:
                self.check_future_schedules()
            from pipeline.lifecycle import backlog_status
            coverage=backlog_status(self.config,self.recovery.get_states(),self.youtube_config.get("expected_channel_id"))
            self.logger.info("Schedule backlog: %s confirmed / %s eligible future slots; %s open, %s reserved unconfirmed.",coverage['confirmed'],coverage['target'],coverage['open'],coverage['unconfirmed'])
        if execute and self.publishing_config.get('auto_upload') is True and (self.last_playlist_check is None or time.monotonic()-self.last_playlist_check>=300):
            self.last_playlist_check=time.monotonic()
            try:
                from pipeline.playlist_assignment import retry
                retry(self.config,self.queue,self.logger)
            except Exception: self.logger.warning('Optional playlist retry failed; upload state unchanged')
        if execute and self.publishing_config.get("auto_upload") is not True:
            return 'disabled'
        clip = self.get_next_clip()

        if clip is None:
            if getattr(self,'_has_held_duplicate',False):
                self.logger.info('Remaining approved clips require duplicate review.')
                return 'duplicate_review_required'
            self.logger.info(
                "No eligible publishing jobs."
            )

            return "idle"

        queue_id = clip["id"]
        self._flow_selected=queue_id

        existing_state = self.recovery.get_state(
            queue_id
        )

        if self.schedule:
            from pipeline.lifecycle import choose_slot, utc
            if existing_state:
                slot=existing_state.get("publish_at")
                if not slot or utc(slot)<=datetime.now(timezone.utc)+timedelta(minutes=5):
                    if execute and self.publishing_config.get("auto_upload") is True:
                        self.recovery.require_reconciliation(queue_id,"Scheduled slot expired; verify YouTube before further upload.")
                    return "reconciliation_required"
            else:
                slot=choose_slot(self.config,self.recovery,self.youtube_config.get("expected_channel_id"))
                if not slot:
                    self.logger.info("No unreserved future release slot in scheduling window.")
                    return "schedule_full"
            clip=dict(clip,_publish_at=slot)

        if existing_state and existing_state.get("stored_path"):
            clip = dict(clip, video_path=existing_state["stored_path"])

        allowed, reason = self.can_upload()

        if not allowed:

            self.logger.info(reason)

            return "cooldown"

        try:

            self.uploader.verify_file(clip)
            if self.config.get("automation_policy",{}).get("enabled") is True:
                from pipeline.automation_policy import verify_media, limits
                from pipeline.intelligent_editing import evidence_path
                lo,hi=limits(self.config)
                try:
                    side=evidence_path(clip["video_path"])
                    if side.is_file():
                        ev=json.loads(side.read_text(encoding="utf-8"))
                        if ev.get("decision",{}).get("source")=="creator_studio" and ev.get("sha256")==clip.get("video_hash"):
                            lo,hi=1,120
                except (OSError,ValueError,TypeError,NameError):
                    pass
                verify_media(clip["video_path"],minimum=lo,maximum=hi+10,vertical=True)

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
                cached_hashes = index.fingerprinted_hashes(self.channel_id)
                missing_historical_ids = []
                # Index older un-fingerprinted records incrementally; skip re-inspecting
                # unchanged already-fingerprinted history to avoid O(N^2) work.
                for previous in sorted(self.queue.get_clips(), key=lambda c: c["id"]):
                    if (previous["id"] < queue_id and previous["channel_id"] == self.channel_id
                            and previous["status"] != "rejected"):
                        if cached_hashes.get(previous["id"]) == previous["video_hash"]:
                            continue
                        archived = self.recovery.get_state(previous["id"])
                        if archived and archived.get("stored_path") and Path(archived["stored_path"]).is_file():
                            previous = dict(previous, video_path=archived["stored_path"])
                        elif not Path(previous["video_path"]).is_file():
                            stored = self.storage.storage_directory / (previous["video_hash"] + Path(previous["video_path"]).suffix.lower())
                            previous = dict(previous, video_path=str(stored))
                        if not Path(previous["video_path"]).is_file():
                            missing_historical_ids.append(previous["id"])
                            self.logger.warning(
                                "Incomplete duplicate verification for queue ID %s: prior clip #%s (%s) has no media or saved fingerprint; exact-hash matching remains enforced",
                                queue_id, previous["id"], previous["status"]
                            )
                            continue
                        index.inspect(previous, historical=True)
                assessment = dict(index.assess(clip))
                missing_uploaded_ids = [
                    previous_id for previous_id in assessment.get("unfingerprinted_uploaded_ids", [])
                ]
                is_incomplete = bool(missing_historical_ids or assessment.get("incomplete_verification"))
                assessment["incomplete_verification"] = is_incomplete
                assessment["missing_historical_ids"] = missing_historical_ids
                assessment["missing_uploaded_ids"] = missing_uploaded_ids
                assessment["coverage_status"] = "incomplete" if is_incomplete else "complete"
                self.last_duplicate_assessment = assessment
                if assessment["matches"] and not assessment["reviewed"]:
                    self.logger.warning("Duplicate review required for queue ID %s", queue_id)
                    return "duplicate_review_required"
                block_incomplete = self.config.get("duplicates", {}).get("block_on_incomplete") is True
                if is_incomplete and (block_incomplete or (self.config.get("duplicates", {}).get("require_complete_uploaded_history") is True and missing_uploaded_ids)):
                    self.logger.warning(
                        "Duplicate verification incomplete (missing historical IDs=%s); upload held per duplicate safety policy",
                        missing_historical_ids,
                    )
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

        if self.schedule:
            from pipeline.lifecycle import confirm_schedules
            try:
                if not confirm_schedules(self.uploader.youtube,self.recovery,expected_channel):
                    # An unresolved *earlier* upload keeps its reservation. Do not
                    # retry it or reuse its slot, but independent new clips may proceed.
                    self.logger.warning("Earlier schedule requires review; reservation retained. Continuing independent eligible uploads.")
            except Exception:
                self.logger.exception("Cannot verify earlier schedule")
                return "api_error"

        try:

            from pipeline.lifecycle import settings
            if settings(self.config)['protect']:
                import shutil
                source_path=Path(clip["video_path"])
                destination=self.storage.storage_directory/(clip["video_hash"]+source_path.suffix.lower())
                if not destination.exists() and shutil.disk_usage(self.storage.storage_directory).free < source_path.stat().st_size+64*1024**2:
                    self.logger.warning("Not enough free space to safely archive the next upload")
                    return "storage_error"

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

        if not self.refresh_upload_gate(): return "editing_review_pause"
        try:

            recovery_state = self.recovery.begin_attempt(

                queue_id=queue_id,

                stored_path=stored_path,

                video_hash=clip["video_hash"],

                total_bytes=stored_path.stat().st_size,

                destination_channel_id=expected_channel,
                privacy_status=self.upload_privacy,
                publish_at=clip.get("_publish_at")
            )

        except Exception:

            self.logger.exception(
                "Unable to initialize persistent upload attempt."
            )

            return "recovery_error"

        def recheck_authorization():
            if not self.refresh_upload_gate():
                # Treat an interrupted upload as uncertain; never open a new session blindly.
                raise RuntimeError('Live upload authorization or gate changed.')
            allowed, reason = self.authorization.verify(clip)
            if not allowed:
                raise RuntimeError("Source authorization revoked or unavailable.")
            if clip.get("_publish_at"):
                from pipeline.lifecycle import utc
                if utc(clip["_publish_at"]) <= datetime.now(timezone.utc)+timedelta(minutes=1):
                    self.recovery.require_reconciliation(queue_id,"Scheduled slot too close or expired; verify YouTube.")
                    raise RuntimeError("Scheduled slot expired.")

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

            if getattr(error, "_clipforge_proven_not_started", False) and getattr(error, "status", None) in self.RETRYABLE_HTTP_ERRORS:

                retryable = True

            if isinstance(error, KeyboardInterrupt):

                retryable = True

            definitely_not_started = bool(
                getattr(error, "_clipforge_proven_not_started", False)
            )
            err_msg = (str(error) or type(error).__name__)[:240]
            self.logger.warning(
                "Upload attempt for queue ID %s failed (%s): %s",
                queue_id,
                type(error).__name__,
                err_msg,
            )

            err_reason = (getattr(error, "reason", None) or "").lower()
            err_lower = err_msg.lower()
            is_remote_limit = (
                definitely_not_started
                and current is not None
                and current.get("state") == "uploading"
                and not current.get("session_uri")
                and not current.get("youtube_video_id")
                and (
                    err_reason in {"uploadlimitexceeded", "quotaexceeded"}
                    or "uploadlimitexceeded" in err_lower
                    or "exceeded the number of videos" in err_lower
                )
            )
            if is_remote_limit and self.recovery.defer_prestart_limit(queue_id, err_msg):
                self._remote_limit_wait_seconds = 1800
                return "upload_limit_cooldown"

            state = self.recovery.record_failure(

                queue_id,

                error=err_msg if definitely_not_started else "Upload interrupted or unsuccessful.",

                retryable=retryable,

                definitely_not_started=definitely_not_started
            )

            self.logger.warning(
                "Upload recovery state: %s",
                state
            )

            if state == "failed":

                self.queue.mark_failed(

                    queue_id,

                    err_msg if (definitely_not_started and err_msg) else "Maximum upload attempts exhausted."
                )

            if isinstance(error, KeyboardInterrupt):

                raise

            return state

        self.logger.info(

            "Upload completed: %s",

            result["youtube_url"]
        )

        if result.get("privacy_status") != self.upload_privacy:
            self.logger.warning("YouTube returned visibility %s instead of %s; upload saved, worker paused. Verify YouTube Studio.", result.get("privacy_status"), self.upload_privacy)
            return "visibility_mismatch"

        try:
            from pipeline.playlist_assignment import enqueue
            uploaded=self.queue.get_clip(queue_id)
            if uploaded and uploaded.get('youtube_video_id'): enqueue(self.config,self.queue,uploaded,uploaded['youtube_video_id'])
        except Exception: self.logger.warning('Playlist queue registration failed; video upload already completed')
        self.last_cleanup=0

        if self.schedule:
            from pipeline.lifecycle import utc
            try: valid_schedule=utc(result.get("publish_at") or "")==utc(clip["_publish_at"])
            except (ValueError,TypeError): valid_schedule=False
            if not valid_schedule:
                self.logger.warning("YouTube did not confirm requested schedule; check YouTube Studio. No duplicate upload.")
                return "schedule_review_required"
            with self.recovery.connect() as c:
                c.execute("UPDATE upload_recovery SET schedule_confirmed=1 WHERE queue_id=? AND state='completed'",(queue_id,))
        return "uploaded"

    def check_future_schedules(self):
        """Periodic read-only check; never release reservations or duplicate uploads."""
        from pipeline.lifecycle import inspect_future_schedules, utc
        tick=time.monotonic()
        if self.last_schedule_check is not None and tick-self.last_schedule_check<1800: return
        self.last_schedule_check=tick
        try:
            channel=self.youtube_config.get('expected_channel_id')
            if not any(r.get('destination_channel_id')==channel and r.get('publish_at') and utc(r['publish_at'])>datetime.now(timezone.utc) for r in self.recovery.get_states('completed')): return
            if self.connect_youtube()!='connected':
                self.logger.warning('Future schedule verification unavailable; local reservations retained.')
                return
            report=inspect_future_schedules(self.uploader.youtube,self.recovery,channel)
            if report['mismatched']:
                self.logger.warning('Future schedule mismatch, queue IDs %s. Review in YouTube Studio; no automatic reupload.',report['mismatched'])
            else:
                self.logger.info('Future schedule remote verification: %s matching uploads.',len(report['matched']))
        except Exception:
            self.logger.warning('Future schedule verification failed; local reservations retained.',exc_info=True)

    def cleanup_media(self):
        from pipeline.lifecycle import Cleanup, settings
        if not settings(self.config)["cleanup"] or time.monotonic()-self.last_cleanup<300 and self.last_cleanup: return
        # Respect a live cleanup opt-out and refuse path/identity changes until restart.
        path=getattr(self,'live_config_path',None)
        if path is not None:
            import yaml
            try:
                current=self._read_live_config(path)
                if not settings(current)['cleanup']: return
                for section, keys in (('processing',('database_path','workspace_directory')),('publishing',('database_path','storage_directory','channel_id')),('youtube',('expected_channel_id',))):
                    if any(current.get(section,{}).get(k)!=self.config.get(section,{}).get(k) for k in keys): return
            except (OSError,ValueError,TypeError,AttributeError,RuntimeError,yaml.YAMLError): return
        self.last_cleanup=time.monotonic()
        try:
            cleaner=Cleanup(self.config,self.queue,self.recovery)
            from pipeline.media_retention import prune_terminal_attempts
            # Local retention must run even without internet or upload candidates.
            count, reclaimed = prune_terminal_attempts(cleaner)
            try:
                if cleaner.candidates() and self.connect_youtube() == "connected":
                    count += cleaner.run(self.uploader.youtube)
            except Exception:
                self.logger.warning('Remote retention verification unavailable; unresolved upload media retained',exc_info=True)
            extra, freed = prune_terminal_attempts(cleaner)
            self.logger.info("Verified storage cleanup: %s media files removed (terminal attempt bytes reclaimed: %.2f MiB)",count+extra,(reclaimed+freed)/1024**2)
        except Exception:
            self.logger.exception("Storage cleanup failed safely; retained unresolved files")

    def request_stop(self):

        self.stop_event.set()

    def run_continuously(self, execute=False, maintenance=False):

        from pipeline.process_containment import install_shutdown_handlers
        self.stop_event.clear()
        install_shutdown_handlers(on_stop=self.request_stop)

        self.logger.info(
            "Publishing worker started"
        )

        self.logger.info(
            "Check interval: %s seconds",
            self.check_interval
        )

        retry_delay = self.initial_retry_delay

        try:

            while not self.stop_event.is_set():

                result = self.process_once(
                    execute=execute, maintenance=maintenance
                )

                if self.stop_event.is_set():

                    break

                if result == "network_error":

                    self.logger.warning(
                        "Network error. Retrying in %s seconds",
                        retry_delay
                    )

                    self.stop_event.wait(retry_delay)

                    retry_delay = min(
                        retry_delay * 2,
                        self.max_retry_delay
                    )

                    continue

                # Successful connection or normal idle state
                # resets the exponential backoff.

                if result in {"auth_error", "api_error"}:
                    self.logger.warning("Publishing %s; will retry without resetting any upload reservation in %s seconds", result, retry_delay)
                    self.stop_event.wait(retry_delay)
                    retry_delay=min(retry_delay*2,self.max_retry_delay)
                    continue

                retry_delay = self.initial_retry_delay
                if result == 'upload_limit_cooldown':
                    wait_s = int(getattr(self, '_remote_limit_wait_seconds', 1800) or 1800)
                    self.logger.warning('YouTube remote upload/rate limit reached; pausing uploads cleanly for %ss without failing clips.', wait_s)
                    self.stop_event.wait(wait_s)
                    continue
                if result == 'visibility_mismatch':
                    self.logger.warning('Publishing safety hold retained; inspect YouTube Studio. Checking again after cooldown.')
                    self.stop_event.wait(max(self.check_interval,300))
                    continue
                if result == "config_error":

                    self.logger.error(
                        "Worker paused due to %s",
                        result
                    )

                    break

                if result in {"invalid_clip", "storage_error"}:
                    # Keep the profile alive and allow other independent clips through.
                    self.logger.warning("Selected clip requires attention; deferred, worker continues.")

                self.stop_event.wait(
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