import logging
import threading
import time
import math

from datetime import datetime, timezone

from pipeline.process_containment import install_shutdown_handlers
from pipeline.source_config import SourceConfigManager
from pipeline.source_registry import SourceRegistry
from pipeline.youtube_discovery import YouTubeDiscoveryEngine
from pipeline.source_monitor import SourceMonitor
from pipeline.source_retry import SourceRetryManager


logger = logging.getLogger("clipforge.source_monitor")


class SourceMonitorWorker:

    def __init__(self, config):

        from pipeline.privacy_consent import require
        require(config)
        from pipeline.local_source_policy import require_remote
        require_remote(config)
        self.config = config

        self.settings = config.get(
            "source_monitor", {}
        )

        self.enabled = self.settings.get(
            "enabled", False
        )

        self.check_interval = self.settings.get(
            "check_interval_seconds", 300
        )

        if (
            type(self.check_interval) is not int
            or self.check_interval < 1
        ):

            raise ValueError(
                "check_interval_seconds must be "
                "a positive integer."
            )

        self.sources_file = self.settings.get(
            "sources_file", "sources.yaml"
        )

        self.database_path = self.settings.get(
            "database_path",
            "database/source_registry.db"
        )

        self.config_manager = SourceConfigManager(
            self.sources_file
        )

        self.registry = SourceRegistry(
            self.database_path
        )

        self.discovery_engine = YouTubeDiscoveryEngine(

            max_videos=self.settings.get(
                "max_videos_per_source", 15
            ),

            request_timeout=self.settings.get(
                "request_timeout_seconds", 30
            )

        )

        self.monitor = SourceMonitor(

            registry=self.registry,

            discovery_engine=self.discovery_engine,

            first_run_policy=self.settings.get(
                "first_run_policy", "baseline"
            ),

            discover_videos=self.settings.get(
                "discover_videos", True
            ),

            discover_shorts=self.settings.get(
                "discover_shorts", False
            ),

            discover_livestreams=self.settings.get(
                "discover_livestreams", False
            )

        )

        self.retry_manager = SourceRetryManager(

            initial_delay=self.settings.get(
                "retry_delay_seconds", 15
            ),

            max_delay=self.settings.get(
                "max_retry_delay_seconds", 300
            ),

            max_retries=self.settings.get(
                "max_retries", 3
            ),
            database_path=self.database_path

        )

        self.running = False
        self.stop_event = threading.Event()

        self.cycle_count = 0

    # ==========================================
    # TIME UTILITIES
    # ==========================================

    @staticmethod
    def utc_now():

        return datetime.now(timezone.utc)

    # ==========================================
    # SOURCE SCHEDULING
    # ==========================================

    def is_source_due(self, source):

        stored_source = self.registry.get_source(
            source.id
        )

        if stored_source is None:

            return True

        last_checked = stored_source.get(
            "last_checked_at"
        )

        if not last_checked:

            return True

        try:

            last_checked_time = (
                datetime.fromisoformat(last_checked)
            )

            if last_checked_time.tzinfo is None:

                last_checked_time = (
                    last_checked_time.replace(
                        tzinfo=timezone.utc
                    )
                )

        except (ValueError, TypeError):

            return True

        elapsed = (

            self.utc_now() - last_checked_time

        ).total_seconds()

        return (
            elapsed >= source.check_interval_seconds
        )

    # ==========================================
    # RESULT LOGGING
    # ==========================================

    @staticmethod
    def log_result(result):

        if not result.success:

            logger.error(

                "Source '%s' failed: %s",

                result.source_name,

                result.error

            )

            return

        logger.info(

            "Source=%s | Discovered=%d | "
            "Baseline=%d | Known=%d | New=%d | "
            "Eligible=%d | Skipped=%d",

            result.source_name,

            result.discovered,

            result.baseline,

            result.known,

            result.new,

            result.eligible,

            result.skipped

        )

    # ==========================================
    # RETRY MANAGEMENT
    # ==========================================

    def handle_result(
        self,
        source,
        result
    ):

        previous_failures = (
            self.retry_manager
            .get_state(source.id)
            .consecutive_failures
        )

        if result.success:

            self.retry_manager.record_success(
                source.id
            )

            if previous_failures > 0:

                logger.info(

                    "Source '%s' recovered after "
                    "%d consecutive failures.",

                    source.name,

                    previous_failures

                )

        else:

            delay = (
                self.retry_manager.record_failure(

                    source.id,

                    result.error

                )
            )

            state = self.retry_manager.get_state(
                source.id
            )

            logger.warning(

                "Source '%s' | Failure #%d | "
                "Status=%s | Retry in %d seconds",

                source.name,

                state.consecutive_failures,

                state.status,

                delay

            )

    # ==========================================
    # SINGLE MONITORING CYCLE
    # ==========================================

    def run_once(self, force=False):

        if not self.enabled:

            logger.warning(
                "Source monitoring is disabled."
            )

            return []

        self.cycle_count += 1

        logger.info(

            "Starting monitoring cycle #%d",

            self.cycle_count

        )

        # Reload source configuration every cycle.
        self.config_manager.load()

        sources = self.config_manager.get_enabled()

        if not sources:

            logger.warning(
                "No enabled sources configured."
            )

            return []

        logger.info(

            "Enabled sources: %d",

            len(sources)

        )

        results = []

        for source in sources:

            # Respect retry cooldown.

            if not force:

                if not self.retry_manager.can_retry(
                    source.id
                ):

                    remaining = math.ceil(

                        self.retry_manager
                        .seconds_until_retry(
                            source.id
                        )

                    )

                    logger.info(

                        "Source '%s' is in retry cooldown. "
                        "Remaining: %d seconds.",

                        source.name,

                        remaining

                    )

                    continue

            # Failed sources are eligible for a
            # recovery attempt once cooldown expires.

            retry_state = (
                self.retry_manager.get_state(
                    source.id
                )
            )

            recovering = (
                retry_state.consecutive_failures > 0
            )

            if not force and not recovering:

                if not self.is_source_due(source):

                    logger.info(

                        "Source '%s' is not due yet.",

                        source.name

                    )

                    continue

            logger.info(

                "Checking source: %s",

                source.name

            )

            result = self.monitor.check_source(
                source
            )

            self.log_result(result)

            self.handle_result(
                source,
                result
            )

            results.append(result)
            if result.success and not result.first_run and not result.eligible:
                try:
                    from pipeline.continuous_flow import replenish
                    message=replenish(self,source)
                    logger.info('Flow backfill: %s',message)
                except Exception as exc:
                    from pipeline.source_errors import authentication_required
                    logger.warning('Flow backfill: %s', 'Source authentication challenge; use authorized access' if authentication_required(exc) else 'Historical scan deferred ('+type(exc).__name__+'); see source setup')

        logger.info(
            "Monitoring cycle completed."
        )

        return results

    # ==========================================
    # CONTINUOUS MONITORING
    # ==========================================

    def run_continuous(self):

        if not self.enabled:

            logger.warning(
                "Source monitoring is disabled."
            )

            return

        self.running = True
        self.stop_event.clear()
        install_shutdown_handlers(on_stop=self.stop)

        logger.info(
            "Source monitoring worker started."
        )

        logger.info(

            "Worker polling interval: %d seconds",

            self.check_interval

        )

        try:

            while self.running and not self.stop_event.is_set():

                try:

                    self.run_once()

                except Exception:

                    logger.exception(

                        "Monitoring cycle failed. "
                        "The worker will retry on "
                        "the next polling cycle."

                    )

                if not self.running or self.stop_event.is_set():

                    break

                logger.info(

                    "Next scheduling check in %d seconds.",

                    self.check_interval

                )

                deadline = (
                    time.monotonic()
                    + self.check_interval
                )

                while self.running and not self.stop_event.is_set():

                    remaining = (
                        deadline - time.monotonic()
                    )

                    if remaining <= 0:

                        break

                    self.stop_event.wait(
                        min(1, remaining)
                    )

        except KeyboardInterrupt:

            logger.info(
                "Shutdown requested."
            )

        finally:

            self.running = False

            logger.info(
                "Source monitoring worker stopped."
            )

    # ==========================================
    # WORKER CONTROL
    # ==========================================

    def stop(self):

        self.running = False
        self.stop_event.set()

    def get_statistics(self):

        return self.registry.stats()

    def get_retry_statistics(self):

        return self.retry_manager.get_statistics()