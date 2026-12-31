import logging
import subprocess
import sys
import time
import threading
import os

from pathlib import Path
from dataclasses import dataclass

import yaml
from pipeline.process_containment import attach_process, close_process_job, install_shutdown_handlers

from pipeline.application_lock import ApplicationLock

from pipeline.orchestrator_state import OrchestratorState

from pipeline.processing_queue import ProcessingQueue

from pipeline.processing_scheduler import ProcessingScheduler

from pipeline.publishing_handoff import PublishingHandoff

from pipeline.processing_worker import ProcessingWorker

from pipeline.source_registry import SourceRegistry


logger = logging.getLogger(
    "clipforge.orchestrator"
)


@dataclass
class ManagedService:

    name: str

    command: list

    enabled: bool = True

    process: object = None

    log_handle: object = None

    restart_count: int = 0

    failures: int = 0

    next_start: float = 0

    started_at: float = 0


class ClipForgeOrchestrator:

    def __init__(self, config_path="config.yaml"):

        self.config_path = Path(
            config_path
        ).resolve()

        with self.config_path.open(
            encoding="utf-8"
        ) as file:

            self.config = yaml.safe_load(file)

        if not isinstance(self.config, dict):

            raise ValueError(
                "Invalid application configuration."
            )

        from pipeline.channel_lifecycle import resolve_config_paths
        p = self.config_path
        root_dir = p.parents[3] if (p.parent.parent.name == "profiles" and p.parent.parent.parent.name == "data") else p.parent
        self.config = resolve_config_paths(root_dir, self.config)

        from pipeline.privacy_consent import require
        require(self.config)

        self.settings = self.config.get(
            "orchestrator", {}
        )

        self.service_settings = self.settings.get(
            "services", {}
        )

        self.processing_settings = self.config.get(
            "processing", {}
        )

        self.source_settings = self.config.get(
            "source_monitor", {}
        )

        self.validate_configuration()

        self.stop_event = threading.Event()
        self._periodic_lock = threading.Lock()

        self.log_directory = Path(

            self.settings.get(

                "log_directory",

                "logs/orchestrator"
            )
        ).resolve()

        self.log_directory.mkdir(
            parents=True,
            exist_ok=True
        )

        self.lock = ApplicationLock(

            self.settings.get(

                "instance_lock",

                "database/orchestrator.lock"
            )
        )

        self.state = OrchestratorState(

            self.settings.get(

                "state_file",

                "database/orchestrator_state.json"
            )
        )

        self.queue = ProcessingQueue(

            self.processing_settings.get(

                "database_path",

                "database/processing_queue.db"
            )
        )

        self.registry = SourceRegistry(

            self.source_settings.get(

                "database_path",

                "database/source_registry.db"
            )
        )

        self.scheduler = ProcessingScheduler(

            self.config,

            registry=self.registry,

            queue=self.queue
        )

        self.handoff = PublishingHandoff(
            self.config
        )

        self.services = {}

        self.periodic_tasks = {}

        self.setup_services()

        self.setup_periodic_tasks()

    def validate_configuration(self):

        for key, default in (

            ("poll_interval_seconds", 2),

            ("scheduler_interval_seconds", 30),

            ("handoff_interval_seconds", 30),

            ("health_interval_seconds", 15),

            ("restart_delay_seconds", 10),

            ("max_restart_delay_seconds", 300),

            ("shutdown_timeout_seconds", 45)
        ):

            value = self.settings.get(
                key,
                default
            )

            if type(value) is not int or value < 1:

                raise ValueError(
                    f"Invalid orchestrator setting: {key}"
                )

        if (
            self.settings.get(
                "max_restart_delay_seconds",
                300
            )

            < self.settings.get(
                "restart_delay_seconds",
                10
            )
        ):

            raise ValueError(
                "Maximum restart delay is too small."
            )


    def setup_services(self):

        definitions = {

            "source_monitor": {

                "script": "source_monitor.py",

                "enabled": (

                    self.service_settings.get(
                        "source_monitor",
                        True
                    )

                    and self.source_settings.get(
                        "enabled",
                        False
                    )
                )
            },

            "processing_worker": {

                "script": "processing_worker.py",

                "enabled": (

                    self.service_settings.get(
                        "processing_worker",
                        True
                    )

                    and self.processing_settings.get(
                        "enabled",
                        False
                    )

                    and self.processing_settings.get(
                        "auto_process",
                        False
                    )
                )
            }
        }
        from pipeline.local_source_policy import local_only
        if local_only(self.config):
            for key in ("source_monitor", "processing_worker"): definitions[key]["enabled"]=False
        publishing_settings = self.config.get(
            "publishing", {}
        )

        # Storage maintenance is allowed while automatic uploads are paused, but
        # only inside an enabled profile with explicit lifecycle cleanup consent.
        definitions["publishing_worker"] = {
            "script": "publishing_service.py",
            "enabled": publishing_settings.get('enabled') is True and (
                (self.service_settings.get('publishing_worker') is True and publishing_settings.get('auto_upload') is True)
                or (publishing_settings.get('auto_upload') is not True and self.config.get('lifecycle',{}).get('cleanup') is True)
            )
        }
        definitions["analytics"] = {
            "script": "analytics.py",
            "enabled": self.config.get("analytics", {}).get("enabled") is True
                       and self.service_settings.get("analytics", False) is True
        }
        ig_settings = self.config.get("instagram", {})
        definitions["instagram_worker"] = {
            "script": "instagram_service.py",
            "enabled": (
                ig_settings.get("enabled") is True
                and ig_settings.get("auto_upload") is True
                and ig_settings.get("pause_uploads") is not True
                and self.service_settings.get("instagram_worker", True) is True
            )
        }
        for name, definition in definitions.items():

            self.services[name] = ManagedService(

                name=name,

                enabled=definition["enabled"],

                command=[

                    sys.executable,

                    "-u",

                    definition["script"],

                    "--config",

                    str(self.config_path),

                    "--continuous"
                ]
            )

    def setup_periodic_tasks(self):

        from pipeline.api_data_retention import prune
        definitions = {

            "api_data_retention": (lambda: prune(self.config), 3600),

            "processing_scheduler": (

                self.scheduler.run_once,

                self.settings.get(
                    "scheduler_interval_seconds",
                    30
                )
            ),

            "publishing_handoff": (

                self.handoff.run_once,

                self.settings.get(
                    "handoff_interval_seconds",
                    30
                )
            ),

            "health_monitor": (

                self.update_health,

                self.settings.get(
                    "health_interval_seconds",
                    15
                )
            )
        }

        for name, (function, interval) in definitions.items():

            self.periodic_tasks[name] = {

                "function": function,

                "interval": interval,

                "next_run": 0,

                "enabled": (

                    name in ("health_monitor", "api_data_retention")

                    or self.service_settings.get(
                        name,
                        True
                    )
                )
            }

    def request_stop(self):

        self.stop_event.set()

    def restart_delay(self, failures):

        delay = self.settings.get(
            "restart_delay_seconds",
            10
        )

        maximum = self.settings.get(
            "max_restart_delay_seconds",
            300
        )

        for _ in range(max(0, failures - 1)):

            delay = min(
                delay * 2,
                maximum
            )

            if delay == maximum:

                break

        return delay

    def start_service(self, service):

        if not service.enabled:

            return False

        if self.stop_event.is_set():

            return False

        if (
            service.process is not None
            and service.process.poll() is None
        ):

            return False

        if time.monotonic() < service.next_start:

            return False

        if service.log_handle:

            service.log_handle.close()

        log_path = (

            self.log_directory

            / f"{service.name}.log"
        )

        service.log_handle = log_path.open(

            "a",

            encoding="utf-8"
        )

        options = {"env": dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8:backslashreplace")}

        if os.name == "nt":

            options["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP
            )

        else:

            options["start_new_session"] = True

        try:

            service.process = subprocess.Popen(

                service.command,

                stdout=service.log_handle,

                stderr=subprocess.STDOUT,

                **options
            )
            attach_process(service.process)

        except Exception as error:

            service.process = None
            service.log_handle.close()

            service.log_handle = None

            service.failures += 1

            service.next_start = (

                time.monotonic()

                + self.restart_delay(service.failures)
            )

            self.state.update_service(

                service.name,

                status="startup_failed",

                error=str(error)
            )

            return False

        service.started_at = time.monotonic()

        self.state.update_service(

            service.name,

            status="running",

            pid=service.process.pid,

            restart_count=service.restart_count,

            error=None
        )

        logger.info(
            "Started %s | PID %s",
            service.name,
            service.process.pid
        )

        return True

    def supervise_services(self):

        now = time.monotonic()

        for service in self.services.values():

            if not service.enabled:

                continue

            if service.process is None:

                self.start_service(service)

                continue

            exit_code = service.process.poll()

            if exit_code is None:

                if now - service.started_at >= 300:

                    service.failures = 0

                continue

            close_process_job(service.process)
            service.process = None

            if service.log_handle:

                service.log_handle.close()

                service.log_handle = None

            service.failures += 1

            service.restart_count += 1

            delay = self.restart_delay(
                service.failures
            )

            service.next_start = now + delay

            self.state.update_service(

                service.name,

                status="restart_wait",

                pid=None,

                exit_code=exit_code,

                restart_count=service.restart_count,

                restart_delay=delay
            )

            logger.warning(

                "%s exited with code %s",

                service.name,

                exit_code
            )

    def run_periodic_tasks(self, *, session_id=None):

        if not self._periodic_lock.acquire(blocking=False):

            return

        try:

            for name, task in self.periodic_tasks.items():

                if self.stop_event.is_set() or (session_id and self.state.session_ended(session_id)):

                    return

                if not task["enabled"]:

                    continue

                if time.monotonic() < task["next_run"]:

                    continue

                try:

                    result = task["function"]()

                    if self.stop_event.is_set() or (session_id and self.state.session_ended(session_id)):

                        return

                    if hasattr(result, "to_dict"):

                        result = result.to_dict()

                    self.state.update_service(

                        name,

                        session_id=session_id,

                        status="healthy",

                        last_result=result,

                        error=None
                    )

                except Exception as error:

                    if not self.stop_event.is_set() and not (session_id and self.state.session_ended(session_id)):

                        self.state.update_service(

                            name,

                            session_id=session_id,

                            status="error",

                            error=str(error)
                        )

                    logger.exception(
                        "Periodic task failed: %s",
                        name
                    )

                finally:

                    task["next_run"] = (

                        time.monotonic()

                        + task["interval"]
                    )
        finally:

            self._periodic_lock.release()

    def update_health(self):

        if self.stop_event.is_set():

            return None

        statistics = {

            "sources": self.registry.stats(),

            "processing": self.queue.stats()
        }

        if self.stop_event.is_set():

            return None

        self.state.update_statistics(
            statistics
        )

        return statistics

    def shutdown_services(self):

        all_stopped = True

        for service in self.services.values():

            process = service.process

            if process is not None:

                try:

                    if process.poll() is None:

                        if os.name == "nt":

                            import signal

                            process.send_signal(
                                signal.CTRL_BREAK_EVENT
                            )

                        else:

                            import signal

                            process.send_signal(
                                signal.SIGINT
                            )

                        try:

                            process.wait(

                                timeout=self.settings.get(

                                    "shutdown_timeout_seconds",

                                    45
                                )
                            )

                        except subprocess.TimeoutExpired:

                            ProcessingWorker.terminate_process(
                                process
                            )

                    close_process_job(process)
                    self.state.update_service(

                        service.name,

                        status="stopped",

                        pid=None
                    )

                except Exception as error:

                    all_stopped = False

                    logger.exception(
                        "Failed to stop %s",
                        service.name
                    )

                    self.state.update_service(

                        service.name,

                        status="shutdown_failed",

                        error=str(error)
                    )

                finally:
                    # Release containment even if graceful signalling failed.
                    close_process_job(process)

            if service.log_handle:

                service.log_handle.close()

                service.log_handle = None

        return all_stopped

    def run_once(self):

        if not self.settings.get(
            "enabled",
            False
        ):

            logger.info(
                "Orchestrator is disabled."
            )

            return False

        with self.lock:

            self.state.start()

            try:

                self.run_periodic_tasks()

                self.state.stop()

            except Exception as error:

                self.state.record_error(error)

                self.state.stop("failed")

                raise

        return True

    def run_continuous(self):

        if not self.settings.get(
            "enabled",
            False
        ):

            logger.info(
                "Orchestrator is disabled."
            )

            return

        with self.lock:

            session_id = self.state.start()

            logger.info(
                "ClipForge orchestrator started."
            )

            failed = False
            install_shutdown_handlers(on_stop=self.request_stop)
            periodic_thread = None

            try:

                while not self.stop_event.is_set():

                    self.supervise_services()

                    if periodic_thread is None or not periodic_thread.is_alive():

                        periodic_thread = threading.Thread(
                            target=self.run_periodic_tasks,
                            kwargs={"session_id": session_id},
                            name="clipforge-periodic",
                            daemon=True,
                        )
                        periodic_thread.start()

                    self.stop_event.wait(

                        self.settings.get(

                            "poll_interval_seconds",

                            2
                        )
                    )

            except KeyboardInterrupt:

                self.request_stop()

            except Exception as error:

                failed = True

                self.state.record_error(error)

                logger.exception(
                    "Orchestrator failed."
                )

            finally:

                self.request_stop()
                if periodic_thread is not None and periodic_thread.is_alive():
                    periodic_thread.join(timeout=10)
                    if periodic_thread.is_alive():
                        logger.warning("Periodic background task did not exit within 10s; locking state against late writes.")

                stopped = self.shutdown_services()

                self.state.stop(

                    "stopped"

                    if stopped and not failed

                    else "failed"
                )

                logger.info(
                    "ClipForge orchestrator stopped."
                )
