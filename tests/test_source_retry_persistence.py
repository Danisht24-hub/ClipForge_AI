from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timezone, timedelta

from pipeline.source_retry import SourceRetryManager


class FakeClock:

    def __init__(self):

        self.current_time = datetime(
            2026, 12, 2,
            tzinfo=timezone.utc
        )

    def now(self):

        return self.current_time

    def advance(self, seconds):

        self.current_time += timedelta(
            seconds=seconds
        )


def main():

    print("=" * 60)
    print("CLIPFORGE AI - PERSISTENT RETRY TEST")
    print("=" * 60)

    with TemporaryDirectory() as directory:

        database_path = (
            Path(directory) / "retry_test.db"
        )

        clock = FakeClock()

        def create_manager():

            return SourceRetryManager(

                initial_delay=15,

                max_delay=300,

                max_retries=3,

                clock=clock.now,

                database_path=database_path

            )

        source_id = "test_source"

        manager = create_manager()

        # TEST 1

        print("\n[TEST 1] Persistent failure state")

        manager.record_failure(
            source_id,
            "Network unavailable"
        )

        clock.advance(15)

        manager.record_failure(
            source_id,
            "Second failure"
        )

        assert manager.get_state(
            source_id
        ).consecutive_failures == 2

        print("PASS: Failure state recorded.")

        # TEST 2

        print("\n[TEST 2] Application restart")

        manager = create_manager()

        state = manager.get_state(source_id)

        assert state.consecutive_failures == 2

        assert state.total_failures == 2

        assert state.last_error == "Second failure"

        print("PASS: Failure state survived restart.")

        # TEST 3

        print("\n[TEST 3] Persistent cooldown")

        assert not manager.can_retry(source_id)

        assert manager.seconds_until_retry(
            source_id
        ) == 30

        clock.advance(30)

        assert manager.can_retry(source_id)

        print("PASS: Cooldown survived restart.")

        # TEST 4

        print("\n[TEST 4] Continued exponential backoff")

        delay = manager.record_failure(
            source_id,
            "Third failure"
        )

        assert delay == 60

        print("PASS: Retry count preserved.")

        # TEST 5

        print("\n[TEST 5] Persistent recovery")

        clock.advance(60)

        manager.record_success(source_id)

        manager = create_manager()

        state = manager.get_state(source_id)

        assert state.status == "healthy"

        assert state.consecutive_failures == 0

        assert state.total_failures == 3

        assert state.total_successes == 1

        assert state.next_retry_at is None

        print("PASS: Recovery state persisted.")

        # TEST 6

        print("\n[TEST 6] Persistent reset")

        manager.reset(source_id)

        manager = create_manager()

        state = manager.get_state(source_id)

        assert state.total_failures == 0

        assert state.total_successes == 0

        assert manager.can_retry(source_id)

        print("PASS: Reset persisted successfully.")

    print("\n" + "=" * 60)
    print("ALL PERSISTENT RETRY TESTS PASSED")
    print("=" * 60)


if __name__ == "__main__":

    main()