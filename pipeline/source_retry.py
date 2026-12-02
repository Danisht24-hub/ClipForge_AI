import sqlite3

from pathlib import Path
from contextlib import closing
from dataclasses import dataclass, asdict
from datetime import datetime, timezone, timedelta
from typing import Callable


@dataclass
class RetryState:

    consecutive_failures: int = 0
    total_failures: int = 0
    total_successes: int = 0

    last_error: str | None = None

    last_failure_at: datetime | None = None
    next_retry_at: datetime | None = None

    status: str = "healthy"

    def to_dict(self):

        data = asdict(self)

        for key in (
            "last_failure_at",
            "next_retry_at"
        ):

            if data[key] is not None:
                data[key] = data[key].isoformat()

        return data


class SourceRetryManager:

    def __init__(
        self,
        initial_delay=15,
        max_delay=300,
        max_retries=3,
        clock: Callable | None = None,
        database_path=None
    ):

        for name, value in (
            ("initial_delay", initial_delay),
            ("max_delay", max_delay),
            ("max_retries", max_retries)
        ):

            if type(value) is not int or value < 1:

                raise ValueError(
                    f"{name} must be a positive integer."
                )

        if max_delay < initial_delay:

            raise ValueError(
                "max_delay cannot be less than initial_delay."
            )

        self.initial_delay = initial_delay
        self.max_delay = max_delay
        self.max_retries = max_retries

        self.states = {}

        self.clock = clock or (
            lambda: datetime.now(timezone.utc)
        )

        self.database_path = (
            Path(database_path)
            if database_path is not None
            else None
        )

        if self.database_path is not None:

            self.database_path.parent.mkdir(
                parents=True,
                exist_ok=True
            )

            self._initialize_database()
            self._load_states()

    # ==========================================
    # DATABASE INITIALIZATION
    # ==========================================

    def _connect(self):

        connection = sqlite3.connect(
            str(self.database_path),
            timeout=30
        )

        connection.row_factory = sqlite3.Row

        return connection

    def _initialize_database(self):

        with closing(self._connect()) as connection:

            with connection:

                connection.execute(
                    "PRAGMA journal_mode = WAL"
                )

                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS source_retry_states (

                        source_id TEXT PRIMARY KEY,

                        consecutive_failures INTEGER NOT NULL,

                        total_failures INTEGER NOT NULL,

                        total_successes INTEGER NOT NULL,

                        last_error TEXT,

                        last_failure_at TEXT,

                        next_retry_at TEXT,

                        status TEXT NOT NULL

                    )
                    """
                )

    # ==========================================
    # PERSISTENT STATE LOADING
    # ==========================================

    @staticmethod
    def _parse_datetime(value):

        if value is None:
            return None

        return datetime.fromisoformat(value)

    def _load_states(self):

        with closing(self._connect()) as connection:

            rows = connection.execute(
                """
                SELECT *
                FROM source_retry_states
                """
            ).fetchall()

        for row in rows:

            self.states[row["source_id"]] = RetryState(

                consecutive_failures=(
                    row["consecutive_failures"]
                ),

                total_failures=row["total_failures"],

                total_successes=row["total_successes"],

                last_error=row["last_error"],

                last_failure_at=self._parse_datetime(
                    row["last_failure_at"]
                ),

                next_retry_at=self._parse_datetime(
                    row["next_retry_at"]
                ),

                status=row["status"]

            )

    # ==========================================
    # SAVE STATE
    # ==========================================

    def _save_state(self, source_id):

        if self.database_path is None:
            return

        state = self.states[source_id].to_dict()

        with closing(self._connect()) as connection:

            with connection:

                connection.execute(
                    """
                    INSERT INTO source_retry_states (

                        source_id,

                        consecutive_failures,

                        total_failures,

                        total_successes,

                        last_error,

                        last_failure_at,

                        next_retry_at,

                        status

                    )

                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)

                    ON CONFLICT(source_id)

                    DO UPDATE SET

                        consecutive_failures =
                            excluded.consecutive_failures,

                        total_failures =
                            excluded.total_failures,

                        total_successes =
                            excluded.total_successes,

                        last_error =
                            excluded.last_error,

                        last_failure_at =
                            excluded.last_failure_at,

                        next_retry_at =
                            excluded.next_retry_at,

                        status =
                            excluded.status
                    """,
                    (
                        source_id,
                        state["consecutive_failures"],
                        state["total_failures"],
                        state["total_successes"],
                        state["last_error"],
                        state["last_failure_at"],
                        state["next_retry_at"],
                        state["status"]
                    )
                )

    # ==========================================
    # RETRY STATE MANAGEMENT
    # ==========================================

    def get_state(self, source_id):

        if source_id not in self.states:

            self.states[source_id] = RetryState()

        return self.states[source_id]

    def calculate_delay(self, failures):

        if failures < 1:
            return 0

        if failures > self.max_retries:
            return self.max_delay

        delay = self.initial_delay * (
            2 ** (failures - 1)
        )

        return min(delay, self.max_delay)

    # ==========================================
    # FAILURE HANDLING
    # ==========================================

    def record_failure(self, source_id, error):

        state = self.get_state(source_id)

        now = self.clock()

        state.consecutive_failures += 1
        state.total_failures += 1

        state.last_error = str(error)
        state.last_failure_at = now

        delay = self.calculate_delay(
            state.consecutive_failures
        )

        state.next_retry_at = (
            now + timedelta(seconds=delay)
        )

        if state.consecutive_failures > self.max_retries:

            state.status = "cooldown"

        else:

            state.status = "retrying"

        self._save_state(source_id)

        return delay

    # ==========================================
    # SUCCESS HANDLING
    # ==========================================

    def record_success(self, source_id):

        state = self.get_state(source_id)

        state.total_successes += 1

        state.consecutive_failures = 0

        state.last_error = None
        state.next_retry_at = None

        state.status = "healthy"

        self._save_state(source_id)

    # ==========================================
    # RETRY SCHEDULING
    # ==========================================

    def can_retry(self, source_id):

        state = self.get_state(source_id)

        if state.next_retry_at is None:
            return True

        return self.clock() >= state.next_retry_at

    def seconds_until_retry(self, source_id):

        state = self.get_state(source_id)

        if state.next_retry_at is None:
            return 0

        remaining = (
            state.next_retry_at - self.clock()
        ).total_seconds()

        return max(0, remaining)

    # ==========================================
    # STATISTICS
    # ==========================================

    def get_statistics(self):

        return {

            source_id: state.to_dict()

            for source_id, state in self.states.items()

        }

    # ==========================================
    # RESET STATE
    # ==========================================

    def reset(self, source_id):

        if self.database_path is not None:

            with closing(self._connect()) as connection:

                with connection:

                    connection.execute(
                        """
                        DELETE FROM source_retry_states

                        WHERE source_id = ?
                        """,
                        (source_id,)
                    )

        self.states.pop(source_id, None)