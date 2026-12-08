import json
import os
import threading
import uuid
import time
import logging

from pathlib import Path
from datetime import datetime, timezone


class OrchestratorState:

    def __init__(self, state_path):

        self.state_path = Path(state_path)

        self.state_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        self.lock = threading.RLock()

        self.state = {

            "application": "ClipForge AI",

            "status": "stopped",

            "pid": None,

            "session_id": None,

            "started_at": None,

            "updated_at": None,

            "stopped_at": None,

            "services": {},

            "statistics": {},

            "last_error": None
        }

    @staticmethod
    def now():

        return datetime.now(
            timezone.utc
        ).isoformat()

    def save(self):

        with self.lock:

            self.state["updated_at"] = self.now()

            temporary_path = self.state_path.with_name(

                self.state_path.name

                + f".{uuid.uuid4().hex}.tmp"
            )

            try:

                temporary_path.write_text(

                    json.dumps(
                        self.state,
                        indent=4,
                        ensure_ascii=False
                    ),

                    encoding="utf-8"
                )

                # Windows readers/antivirus can temporarily deny atomic replacement.
                for attempt in range(8):
                    try:
                        temporary_path.replace(self.state_path)
                        return True
                    except PermissionError:
                        if attempt == 7:
                            raise
                        time.sleep(min(.5, .025 * 2**attempt))
            except OSError as exc:
                # This file is telemetry, not a work queue. Keep the last valid
                # snapshot and let the next heartbeat retry rather than kill workers.
                logging.getLogger(__name__).warning('State snapshot write deferred: %s', type(exc).__name__)
                return False
            finally:
                try: temporary_path.unlink(missing_ok=True)
                except OSError: pass

    def start(self):

        with self.lock:

            self.state.update({

                "status": "running",

                "pid": os.getpid(),

                "session_id": uuid.uuid4().hex,
                "master_launch_id": os.environ.get("CLIPFORGE_MASTER_LAUNCH"),

                "started_at": self.now(),

                "stopped_at": None,

                "last_error": None
            })

            self.save()

    def stop(self, status="stopped"):

        with self.lock:

            self.state["status"] = status

            self.state["stopped_at"] = self.now()

            self.save()

    def update_service(
        self,
        service_name,
        **details
    ):

        with self.lock:

            service = self.state["services"].setdefault(

                service_name,

                {}
            )

            service.update(details)

            service["updated_at"] = self.now()

            self.save()

    def update_statistics(self, statistics):

        with self.lock:

            self.state["statistics"] = statistics

            self.save()

    def record_error(self, error):

        with self.lock:

            self.state["last_error"] = str(error)

            self.save()

    def snapshot(self):

        with self.lock:

            return json.loads(
                json.dumps(self.state)
            )

    @staticmethod
    def read(state_path):

        path = Path(state_path)

        if not path.is_file():
            return None

        for attempt in range(4):
            try:
                return json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                if attempt < 3: time.sleep(.025 * (attempt + 1))
        return None