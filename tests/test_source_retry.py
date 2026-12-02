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
    print("CLIPFORGE AI - SOURCE RETRY TEST")
    print("=" * 60)

    clock = FakeClock()

    manager = SourceRetryManager(

        initial_delay=15,

        max_delay=300,

        max_retries=3,

        clock=clock.now

    )

    source_id = "test_source"

    # TEST 1

    print("\n[TEST 1] Initial healthy state")

    assert manager.can_retry(source_id)

    assert manager.get_state(
        source_id
    ).status == "healthy"

    print("PASS: Initial state is healthy.")

    # TEST 2

    print("\n[TEST 2] First failure")

    delay = manager.record_failure(

        source_id,

        "Simulated network timeout"

    )

    assert delay == 15

    assert not manager.can_retry(
        source_id
    )

    print("PASS: First retry scheduled after 15 seconds.")

    # TEST 3

    print("\n[TEST 3] Cooldown enforcement")

    clock.advance(10)

    assert not manager.can_retry(
        source_id
    )

    assert manager.seconds_until_retry(
        source_id
    ) == 5

    print("PASS: Premature retry prevented.")

    # TEST 4

    print("\n[TEST 4] Retry becomes available")

    clock.advance(5)

    assert manager.can_retry(
        source_id
    )

    print("PASS: Retry available after cooldown.")

    # TEST 5

    print("\n[TEST 5] Exponential backoff")

    delay = manager.record_failure(

        source_id,

        "Second failure"

    )

    assert delay == 30

    clock.advance(delay)

    delay = manager.record_failure(

        source_id,

        "Third failure"

    )

    assert delay == 60

    clock.advance(delay)

    print("PASS: Retry delays increased to 30 and 60 seconds.")

    # TEST 6

    print("\n[TEST 6] Extended cooldown")

    delay = manager.record_failure(

        source_id,

        "Fourth failure"

    )

    assert delay == 300

    assert manager.get_state(
        source_id
    ).status == "cooldown"

    print("PASS: Extended cooldown activated.")

    # TEST 7

    print("\n[TEST 7] Independent source state")

    assert manager.can_retry(
        "another_source"
    )

    assert manager.get_state(
        "another_source"
    ).consecutive_failures == 0

    print("PASS: Sources have independent retry states.")

    # TEST 8

    print("\n[TEST 8] Automatic recovery")

    clock.advance(300)

    assert manager.can_retry(
        source_id
    )

    manager.record_success(
        source_id
    )

    state = manager.get_state(
        source_id
    )

    assert state.consecutive_failures == 0

    assert state.status == "healthy"

    assert state.next_retry_at is None

    assert state.total_failures == 4

    assert state.total_successes == 1

    print("PASS: Successful recovery resets retry state.")

    # TEST 9

    print("\n[TEST 9] Failure after recovery")

    delay = manager.record_failure(

        source_id,

        "New failure after recovery"

    )

    assert delay == 15

    print("PASS: Backoff restarted at initial delay.")

    # TEST 10

    print("\n[TEST 10] Retry state reset")

    manager.reset(source_id)

    assert manager.can_retry(source_id)

    assert manager.get_state(
        source_id
    ).total_failures == 0

    print("PASS: Retry state reset successfully.")

    print("\n" + "=" * 60)
    print("ALL SOURCE RETRY TESTS PASSED")
    print("=" * 60)


if __name__ == "__main__":

    main()