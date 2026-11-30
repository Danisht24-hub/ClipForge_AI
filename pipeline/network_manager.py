import time
import socket
import logging

from datetime import datetime, timezone


class NetworkManager:

    def __init__(self, config=None):

        config = config or {}

        self.hosts = config.get(
            "hosts",
            [
                "youtube.googleapis.com",
                "oauth2.googleapis.com"
            ]
        )

        self.timeout = config.get("timeout", 10)
        self.initial_delay = config.get("initial_delay", 15)
        self.max_delay = config.get("max_delay", 300)

        self.logger = logging.getLogger(
            "ClipForgePublishingWorker"
        )

    def check_host(self, host):

        try:

            with socket.create_connection(
                (host, 443),
                timeout=self.timeout
            ):

                return True

        except OSError:

            return False

    def check_connection(self):

        results = {
            host: self.check_host(host)
            for host in self.hosts
        }

        return {
            "connected": all(results.values()),
            "hosts": results,
            "checked_at": datetime.now(
                timezone.utc
            ).isoformat()
        }

    def is_online(self):

        return self.check_connection()["connected"]

    def wait_for_connection(self, max_attempts=None):

        attempt = 0
        delay = self.initial_delay

        while True:

            result = self.check_connection()

            if result["connected"]:

                self.logger.info(
                    "Network connectivity available"
                )

                return True

            attempt += 1

            unavailable = [
                host
                for host, available in result["hosts"].items()
                if not available
            ]

            self.logger.warning(
                "Network unavailable: %s",
                ", ".join(unavailable)
            )

            if (
                max_attempts is not None
                and attempt >= max_attempts
            ):

                return False

            self.logger.info(
                "Retrying connection in %s seconds",
                delay
            )

            time.sleep(delay)

            delay = min(
                delay * 2,
                self.max_delay
            )