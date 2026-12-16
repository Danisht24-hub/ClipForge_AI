import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time

from pathlib import Path

import yaml
from pipeline.process_containment import attach_process, close_process_job, install_shutdown_handlers

from pipeline.continuous_flow import stage_from_log, silence_limit
from pipeline.processing_queue import ProcessingQueue
from pipeline.processing_scheduler import ProcessingScheduler



logger = logging.getLogger(
    "clipforge.processing_worker"
)


class ProcessingWorker:

    def __init__(self, config_path="config.yaml"):

        self.config_path = Path(
            config_path
        ).resolve()

        with self.config_path.open(
            encoding="utf-8"
        ) as file:

            raw_config = yaml.safe_load(file)

        from pipeline.channel_lifecycle import resolve_config_paths
        p = self.config_path
        root_dir = p.parents[3] if (p.parent.parent.name == "profiles" and p.parent.parent.parent.name == "data") else p.parent
        self.config = resolve_config_paths(root_dir, raw_config)

        from pipeline.privacy_consent import require
        require(self.config)
        from pipeline.local_source_policy import require_remote
        require_remote(self.config)
        self.settings = self.config.get(
            "processing", {}
        )

        self.worker_id = self.settings.get(
            "worker_id",
            "clipforge-worker-01"
        )

        self.queue = ProcessingQueue(

            self.settings.get(
                "database_path",
                "database/processing_queue.db"
            )
        )

        self.scheduler = ProcessingScheduler(
            self.config,
            queue=self.queue
        )

        self.workspace = Path(

            self.settings.get(
                "workspace_directory",
                "data/processing"
            )

        ).resolve()

        self.log_directory = Path(

            self.settings.get(
                "log_directory",
                "logs/processing"
            )

        ).resolve()

        self.workspace.mkdir(
            parents=True,
            exist_ok=True
        )

        self.log_directory.mkdir(
            parents=True,
            exist_ok=True
        )

        self.timeout = self.settings.get(
            "job_timeout_seconds",
            7200
        )

        self.heartbeat_interval = self.settings.get(
            "heartbeat_interval_seconds",
            30
        )

        self.poll_interval = self.settings.get(
            "poll_interval_seconds",
            2
        )

        self.stop_requested = False
        self.stop_event = threading.Event()

    def request_stop(self):

        self.stop_requested = True
        self.stop_event.set()

    @staticmethod
    def terminate_process(process):

        if close_process_job(process):
            process.wait(timeout=30)
            return

        if process.poll() is not None:

            return

        if os.name == "nt":

            result = subprocess.run(

                [
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F"
                ],

                capture_output=True,

                timeout=30
            )

            if (
                result.returncode != 0
                and process.poll() is None
            ):

                raise RuntimeError(
                    "Unable to terminate process tree."
                )

        else:

            os.killpg(
                process.pid,
                signal.SIGKILL
            )

        process.wait(timeout=30)

    def record_failure(
        self,
        job,
        error,
        retryable=True
    ):

        status = self.queue.mark_failed(

            job_id=job["id"],

            worker_id=self.worker_id,

            claim_token=job["claim_token"],

            error=error,

            retryable=retryable,

            retry_delay_seconds=self.settings.get(
                "retry_delay_seconds",
                60
            ),

            max_retry_delay_seconds=self.settings.get(
                "max_retry_delay_seconds",
                900
            )
        )

        current = self.queue.get_job(
            job["id"]
        )

        if status is not None and current:

            self.scheduler.synchronize_job(
                current
            )

        logger.error(
            "Job %s: %s | %s",
            job["id"],
            status,
            error
        )

        return status

    def release_for_shutdown(self,job):
        if self.queue.release_interrupted(job['id'],self.worker_id,job['claim_token']):
            self.scheduler.synchronize_job(self.queue.get_job(job['id']))
            logger.info('Job %s paused safely for shutdown',job['id'])
            return 'paused'
        return 'ownership_lost'

    def execute_claimed_job(self, job):

        job_id = job["id"]

        token = job["claim_token"]

        attempt_directory = (

            self.workspace

            / f"job_{job_id}"

            / f"attempt_{token}"
        )

        attempt_directory.mkdir(
            parents=True,
            exist_ok=True
        )

        result_path = (
            attempt_directory / "result.json"
        )

        log_path = (

            self.log_directory

            / f"job_{job_id}_{token}.log"
        )

        command = [

            sys.executable,

            "-u",

            "-m",

            "pipeline.processing_executor",

            "--config",

            str(self.config_path),

            "--job-id",

            str(job_id),

            "--worker-id",

            self.worker_id,

            "--claim-token",

            token,

            "--workspace",

            str(attempt_directory),

            "--result",

            str(result_path)
        ]

        process_options = {"env": dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8:backslashreplace")}

        if os.name == "nt":

            process_options["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP
            )

        else:

            process_options["start_new_session"] = True

        process = None

        try:

            self.scheduler.synchronize_job(job)

            logger.info("Job %s live log: %s",job_id,log_path)
            with log_path.open(
                "w",
                encoding="utf-8"
            ) as log_file:

                process = subprocess.Popen(

                    command,

                    stdout=log_file,

                    stderr=subprocess.STDOUT,

                    **process_options
                )

                attach_process(process)
                started_at = time.monotonic()

                last_heartbeat = started_at
                last_storage_check = started_at
                last_log_check = started_at
                last_progress = started_at
                last_status_report = started_at
                deadline_seconds = self.timeout
                log_signature = None

                while process.poll() is None:

                    now = time.monotonic()

                    if now-last_storage_check>=15:
                        from pipeline.lifecycle import admission
                        allowed,reason=admission(self.config)
                        last_storage_check=now
                        if not allowed:
                            self.terminate_process(process)
                            # Recovery is local-only; source is reverified before reuse.
                            from pipeline.merge_recovery import recover_job
                            from pipeline.lifecycle import settings as lifecycle_settings
                            try:
                                recover_job(attempt_directory.parent,job['video_id'],cleanup=lifecycle_settings(self.config)['cleanup'],config=self.config)
                            except Exception:
                                logger.warning('Local merge recovery not available; storage deferral remains active',exc_info=True)
                            if self.queue.defer_for_storage(job_id,self.worker_id,token,"Storage protection: "+reason):
                                self.scheduler.synchronize_job(self.queue.get_job(job_id))
                                logger.warning("Job %s deferred for storage: %s",job_id,reason)
                                return "storage_wait"
                            return "ownership_lost"

                    if self.stop_requested:

                        self.terminate_process(
                            process
                        )

                        return self.release_for_shutdown(job)

                    if now-last_log_check >= 15:
                        last_log_check=now
                        try:
                            stat=log_path.stat(); signature=(stat.st_size,stat.st_mtime_ns)
                        except OSError: signature=None
                        if signature != log_signature:
                            log_signature=signature; last_progress=now
                        from pipeline.storage_planning import adaptive_timeout
                        deadline_seconds = adaptive_timeout(self.settings, attempt_directory, job['video_id'])
                        stage=stage_from_log(log_path)
                        if now-last_status_report>=60:
                            logger.info("Job %s | %s | elapsed %dm | last output %ds ago",job_id,stage,int((now-started_at)/60),int(now-last_progress))
                            last_status_report=now
                        if now-last_progress >= silence_limit(stage):
                            self.terminate_process(process)
                            return self.record_failure(job, f'No progress timeout at {stage}; no log output for {int(now-last_progress)}s.', retryable=True)

                    if now - started_at >= deadline_seconds:

                        self.terminate_process(
                            process
                        )

                        return self.record_failure(

                            job,

                            "Processing timeout exceeded at " + stage_from_log(log_path) + ".",

                            retryable=True
                        )

                    if (
                        now - last_heartbeat
                        >= self.heartbeat_interval
                    ):

                        owned = self.queue.heartbeat(

                            job_id,

                            self.worker_id,

                            token
                        )

                        if not owned:

                            self.terminate_process(
                                process
                            )

                            logger.error(
                                "Job ownership lost."
                            )

                            return "ownership_lost"

                        last_heartbeat = now

                    time.sleep(
                        self.poll_interval
                    )

            close_process_job(process)

            if not result_path.is_file():

                return self.record_failure(

                    job,

                    "Executor returned no result."
                )

            result = json.loads(

                result_path.read_text(
                    encoding="utf-8"
                )
            )

            if result.get('storage_deferred') is True:
                if self.queue.defer_for_storage(job_id,self.worker_id,token,result['error']):
                    self.scheduler.synchronize_job(self.queue.get_job(job_id))
                    logger.warning("Job %s deferred before download/render: %s",job_id,result['error'])
                    return 'storage_wait'
                return 'ownership_lost'

            if (
                process.returncode != 0
                or not result.get("success")
            ):

                return self.record_failure(

                    job,

                    result.get(
                        "error",
                        "Processing subprocess failed."
                    ),

                    retryable=result.get(
                        "retryable",
                        True
                    )
                )

            if result.get("job_id") != job_id:

                return self.record_failure(

                    job,

                    "Invalid executor result.",

                    retryable=False
                )

            completed = self.queue.mark_completed(

                job_id=job_id,

                worker_id=self.worker_id,

                claim_token=token,

                result=result
            )

            if not completed:

                return "ownership_lost"

            current = self.queue.get_job(job_id)

            self.scheduler.synchronize_job(
                current
            )

            logger.info(
                "Job %s completed.",
                job_id
            )

            return "completed"

        except (Exception, KeyboardInterrupt) as error:

            if (
                process is not None
                and process.poll() is None
            ):

                try:

                    self.terminate_process(
                        process
                    )

                except Exception:

                    logger.exception(
                        "Process termination failed. "
                        "Leaving job claimed for safety."
                    )

                    return "termination_failed"

            if isinstance(error, KeyboardInterrupt):
                self.stop_requested = True
                return self.release_for_shutdown(job)

            return self.record_failure(

                job,

                str(error) or "Worker interrupted."
            )

        finally:
            close_process_job(process)

    def run_once(self):
        from pipeline.application_lock import ApplicationLock
        lock=ApplicationLock(Path(__file__).resolve().parents[1]/'data'/'shared_processing.lock')
        if not lock.acquire():
            logger.info('Shared processing resource busy; waiting for another profile')
            return None
        try:
            # The publisher's five-minute maintenance can repeatedly miss the
            # brief unlocked interval between long processing jobs. Run local
            # retention ourselves at this already-exclusive pre-claim boundary.
            if (not self.stop_requested and self.settings.get('enabled')
                    and self.settings.get('auto_process')
                    and time.monotonic() - getattr(self, '_last_local_prune', -60) >= 60):
                try:
                    from pipeline.media_retention import prune_before_processing
                    result = prune_before_processing(self.config, self.config_path, lock)
                    if result is not None:
                        self._last_local_prune = time.monotonic()
                        if result[0]:
                            logger.info('Pre-processing retention: removed %s files, reclaimed at least %.2f MiB',
                                        result[0], result[1] / 1024**2)
                except Exception:
                    logger.warning('Pre-processing retention failed safely; storage guard remains active', exc_info=True)
            outcome = self._run_once_with_resource()
            if outcome is not None:
                # After an attempted job, run again before the next claim.
                self._last_local_prune = -60
            return outcome
        finally:
            lock.release()

    def _run_once_with_resource(self):

        if not self.settings.get(
            "enabled",
            False
        ):

            logger.info(
                "Processing is disabled."
            )

            return None

        if not self.settings.get(
            "auto_process",
            False
        ):

            logger.info(
                "Automatic execution is disabled."
            )

            return None

        if self.stop_requested:

            return None

        # Shared processing lock is held by run_once; honor heartbeat lease age
        # across both Windows (job object containment) and POSIX/Linux workers.
        recovered=self.queue.recover_stale_jobs(
            stale_after_seconds=int(self.settings.get('stale_job_timeout_seconds',180)),
            retry_delay_seconds=int(self.settings.get('retry_delay_seconds',60)),
            max_retry_delay_seconds=int(self.settings.get('max_retry_delay_seconds',900)),
            confirmed_worker_stopped=True)
        for item in recovered:
            current=self.queue.get_job(item['job_id'])
            if current: self.scheduler.synchronize_job(current)
            logger.info('Recovered abandoned processing job %s: %s',item['job_id'],item['status'])

        from pipeline.lifecycle import admission
        allowed, reason = admission(self.config)
        if not allowed:
            # A completed temp merge can itself be the reason admission failed.
            # Inspect only pending/retry jobs with durable receipts under this lock.
            from pipeline.merge_recovery import recover_job
            from pipeline.lifecycle import settings as lifecycle_settings
            for status in ('retry_wait','pending'):
                for candidate in self.queue.get_jobs(status=status,limit=100):
                    if candidate.get('reuse_authorized'):
                        try:
                            recover_job(self.workspace/f"job_{candidate['id']}",candidate['video_id'],cleanup=lifecycle_settings(self.config)['cleanup'],config=self.config)
                        except Exception:
                            logger.warning('Local merge recovery unavailable; keeping storage guard active',exc_info=True)
            allowed, reason = admission(self.config)
            if not allowed:
                logger.warning("Automatic processing paused: %s",reason)
                return None

        # One-time recovery of failed Windows encoding jobs after this patch.
        # Never reset auth-challenged jobs or any completed job.
        try:
            from pipeline.encoding_recovery import retry_encoding_failures, retry_fixed_long_audio_failures
            for jid in retry_encoding_failures(self.config,self.queue):
                self.scheduler.synchronize_job(self.queue.get_job(jid))
                logger.info('Requeued job %s once after UTF-8 encoding fix',jid)
            for jid in retry_fixed_long_audio_failures(self.config,self.queue):
                self.scheduler.synchronize_job(self.queue.get_job(jid))
                logger.info('Requeued job %s once after bounded transcription fix',jid)
        except Exception:
            logger.warning('Encoding recovery unavailable; existing queue retained')

        # Metadata is verified inside the isolated
        # executor before downloading anything.

        job = self.queue.claim_next_job(

            worker_id=self.worker_id,

            max_concurrent_jobs=self.settings.get(
                "max_concurrent_jobs",
                1
            ),

            require_metadata_verified=False
        )

        if job is None:

            logger.info(
                "No processing jobs available."
            )

            return None

        logger.info(
            "Claimed job %s | Attempt %s",
            job["id"],
            job["attempts"]
        )

        return self.execute_claimed_job(job)

    def run_continuous(self):

        interval = self.settings.get(
            "check_interval_seconds",
            15
        )

        logger.info(
            "Processing worker started."
        )
        install_shutdown_handlers(on_stop=self.request_stop)

        try:

            while not self.stop_requested:

                outcome = self.run_once()

                if outcome == "termination_failed":

                    break

                if self.stop_requested:

                    break

                # Yield between jobs so another channel can acquire the shared resource.
                self.stop_event.wait(interval)

        except KeyboardInterrupt:

            self.request_stop()

        finally:

            logger.info(
                "Processing worker stopped."
            )