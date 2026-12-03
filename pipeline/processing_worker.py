import json
import logging
import os
import signal
import subprocess
import sys
import time

from pathlib import Path

import yaml
from pipeline.process_containment import attach_process, close_process_job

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

            self.config = yaml.safe_load(file)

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

    def request_stop(self):

        self.stop_requested = True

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

        process_options = {}

        if os.name == "nt":

            process_options["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP
            )

        else:

            process_options["start_new_session"] = True

        process = None

        try:

            self.scheduler.synchronize_job(job)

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

                while process.poll() is None:

                    now = time.monotonic()

                    if now-last_storage_check>=15:
                        from pipeline.lifecycle import admission
                        allowed,reason=admission(self.config)
                        last_storage_check=now
                        if not allowed:
                            self.terminate_process(process)
                            return self.record_failure(job,"Storage protection: "+reason,retryable=True)

                    if self.stop_requested:

                        self.terminate_process(
                            process
                        )

                        return self.record_failure(

                            job,

                            "Worker shutdown requested.",

                            retryable=True
                        )

                    if now - started_at >= self.timeout:

                        self.terminate_process(
                            process
                        )

                        return self.record_failure(

                            job,

                            "Processing timeout exceeded.",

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

            return self.record_failure(

                job,

                str(error) or "Worker interrupted."
            )

        finally:
            close_process_job(process)

    def run_once(self):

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

        from pipeline.lifecycle import admission
        allowed, reason = admission(self.config)
        if not allowed:
            logger.warning("Automatic processing paused: %s",reason)
            return None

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

        try:

            while not self.stop_requested:

                outcome = self.run_once()

                if outcome == "termination_failed":

                    break

                if self.stop_requested:

                    break

                if outcome is None:

                    time.sleep(interval)

        except KeyboardInterrupt:

            self.request_stop()

        finally:

            logger.info(
                "Processing worker stopped."
            )