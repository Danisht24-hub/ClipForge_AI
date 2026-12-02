from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor

import yaml

from pipeline.processing_queue import ProcessingQueue
from pipeline.processing_scheduler import ProcessingScheduler
from pipeline.source_registry import SourceRegistry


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

    print("CLIPFORGE AI - COMPLETE PHASE 19 TEST")

    print("=" * 60)

    passed = 0

    def passed_test(name):

        nonlocal passed

        passed += 1

        print(f"PASS [{passed:02}] {name}")

    with TemporaryDirectory() as directory:

        root = Path(directory)

        clock = FakeClock()

        queue = ProcessingQueue(

            root / "processing.db",

            clock=clock.now
        )

        registry = SourceRegistry(
            root / "sources.db"
        )

        # ======================================
        # QUEUE CREATION
        # ======================================

        assert queue.stats()["total_jobs"] == 0

        passed_test("Queue initialization")

        def add_job(
            video_id,
            priority=100,
            verified=True,
            max_attempts=3
        ):

            return queue.add_job(

                source_id="test_source",

                video_id=video_id,

                video_url=(
                    f"https://example.com/{video_id}"
                ),

                priority=priority,

                max_attempts=max_attempts,

                reuse_authorized=True,

                metadata_verified=verified
            )

        first = add_job("VIDEO_001")

        second = add_job(
            "VIDEO_002",
            priority=200
        )

        third = add_job(
            "VIDEO_003",
            priority=300,
            verified=False
        )

        assert queue.stats()["total_jobs"] == 3

        passed_test("Job creation")

        assert add_job("VIDEO_001") is None

        passed_test("Duplicate prevention")

        try:

            queue.add_job(

                source_id="test_source",

                video_id="UNAUTHORIZED",

                video_url="https://example.com/test",

                reuse_authorized=False
            )

        except PermissionError:

            pass

        else:

            raise AssertionError(
                "Unauthorized job accepted."
            )

        passed_test("Authorization enforcement")

        # ======================================
        # JOB CLAIMING
        # ======================================

        job = queue.claim_next_job(
            "worker_1"
        )

        assert job["id"] == second

        assert job["attempts"] == 1

        assert job["status"] == "running"

        passed_test(
            "Priority scheduling and metadata gate"
        )

        assert queue.claim_next_job(
            "worker_2"
        ) is None

        passed_test(
            "Maximum concurrency enforcement"
        )

        token = job["claim_token"]

        assert queue.heartbeat(

            second,

            "worker_1",

            token
        )

        assert not queue.heartbeat(

            second,

            "wrong_worker",

            token
        )

        assert not queue.heartbeat(

            second,

            "worker_1",

            "wrong_token"
        )

        passed_test(
            "Worker ownership and heartbeat"
        )

        assert queue.mark_completed(

            second,

            "worker_1",

            token,

            result={
                "clips_generated": 3
            }
        )

        assert queue.get_job(
            second
        )["status"] == "completed"

        assert queue.get_job(
            second
        )["result"]["clips_generated"] == 3

        passed_test(
            "Successful completion and result storage"
        )

        # ======================================
        # RETRY MANAGEMENT
        # ======================================

        job = queue.claim_next_job(
            "worker_1"
        )

        assert job["id"] == first

        old_token = job["claim_token"]

        status = queue.mark_failed(

            first,

            "worker_1",

            old_token,

            "Simulated failure"
        )

        assert status == "retry_wait"

        assert queue.claim_next_job(
            "worker_1"
        ) is None

        passed_test(
            "Retry scheduling and cooldown"
        )

        clock.advance(60)

        job = queue.claim_next_job(
            "worker_1"
        )

        assert job["attempts"] == 2

        assert job["claim_token"] != old_token

        assert not queue.mark_completed(

            first,

            "worker_1",

            old_token
        )

        passed_test(
            "Retry claim and stale token protection"
        )

        status = queue.mark_failed(

            first,

            "worker_1",

            job["claim_token"],

            "Second failure"
        )

        assert status == "retry_wait"

        clock.advance(119)

        assert queue.claim_next_job(
            "worker_1"
        ) is None

        clock.advance(1)

        job = queue.claim_next_job(
            "worker_1"
        )

        assert job["attempts"] == 3

        passed_test(
            "Exponential retry backoff"
        )

        status = queue.mark_failed(

            first,

            "worker_1",

            job["claim_token"],

            "Third failure"
        )

        assert status == "failed"

        passed_test(
            "Maximum attempt enforcement"
        )

        assert queue.retry_job(first)

        reset_job = queue.get_job(first)

        assert reset_job["attempts"] == 0

        assert reset_job["status"] == "pending"

        assert not reset_job["metadata_verified"]

        assert queue.cancel_job(first)

        passed_test(
            "Manual retry and cancellation"
        )

        # ======================================
        # METADATA VERIFICATION
        # ======================================

        assert queue.mark_metadata_verified(
            third
        )

        job = queue.claim_next_job(
            "worker_3"
        )

        assert job["id"] == third

        passed_test(
            "Metadata verification releases job"
        )

        # ======================================
        # INTERRUPTED JOB RECOVERY
        # ======================================

        clock.advance(180)

        stale_jobs = queue.get_stale_jobs(
            180
        )

        assert len(stale_jobs) == 1

        try:

            queue.recover_stale_jobs()

        except RuntimeError:

            pass

        else:

            raise AssertionError(
                "Unsafe recovery was allowed."
            )

        recovered = queue.recover_stale_jobs(

            stale_after_seconds=180,

            confirmed_worker_stopped=True
        )

        assert len(recovered) == 1

        assert recovered[0]["job_id"] == third

        assert queue.get_job(
            third
        )["status"] == "retry_wait"

        passed_test(
            "Interrupted job recovery safeguards"
        )

        clock.advance(60)

        job = queue.claim_next_job(
            "worker_4"
        )

        assert job["id"] == third

        assert queue.mark_completed(

            third,

            "worker_4",

            job["claim_token"]
        )

        passed_test(
            "Recovered job execution"
        )

        # ======================================
        # CONCURRENT CLAIMING
        # ======================================

        fourth = add_job(
            "VIDEO_004"
        )

        def attempt_claim(worker_id):

            worker_queue = ProcessingQueue(

                root / "processing.db",

                clock=clock.now
            )

            return worker_queue.claim_next_job(

                worker_id,

                max_concurrent_jobs=2
            )

        with ThreadPoolExecutor(
            max_workers=2
        ) as executor:

            results = list(
                executor.map(
                    attempt_claim,
                    [
                        "parallel_worker_1",
                        "parallel_worker_2"
                    ]
                )
            )

        successful_claims = [

            result

            for result in results

            if result is not None
        ]

        assert len(successful_claims) == 1

        claimed = successful_claims[0]

        assert claimed["id"] == fourth

        assert queue.mark_completed(

            fourth,

            claimed["worker_id"],

            claimed["claim_token"]
        )

        passed_test(
            "Concurrent atomic claim protection"
        )

        # ======================================
        # SOURCE REGISTRY INTEGRATION
        # ======================================

        registry.register_source(

            source_id="authorized_source",

            source_name="Authorized Source",

            channel_id="TEST_CHANNEL_001"
        )

        registry.register_source(

            source_id="unauthorized_source",

            source_name="Unauthorized Source",

            channel_id="TEST_CHANNEL_002"
        )

        source_file = root / "sources.yaml"

        source_configuration = {

            "version": 1,

            "sources": [

                {

                    "id": "authorized_source",

                    "name": "Authorized Source",

                    "platform": "youtube",

                    "enabled": True,

                    "channel_id": "TEST_CHANNEL_001",

                    "reuse_authorized": True,

                    "category": "educational",

                    "detector": "v2"
                },

                {

                    "id": "unauthorized_source",

                    "name": "Unauthorized Source",

                    "platform": "youtube",

                    "enabled": True,

                    "channel_id": "TEST_CHANNEL_002",

                    "reuse_authorized": False
                }
            ]
        }

        source_file.write_text(

            yaml.safe_dump(
                source_configuration
            ),

            encoding="utf-8"
        )

        registry.register_video(

            source_id="authorized_source",

            video_id="DISCOVERED_001",

            video_url=(
                "https://example.com/discovered1"
            ),

            duration_seconds=600,

            status="discovered"
        )

        registry.register_video(

            source_id="unauthorized_source",

            video_id="DISCOVERED_002",

            video_url=(
                "https://example.com/discovered2"
            ),

            duration_seconds=600,

            status="discovered"
        )

        registry.register_video(

            source_id="authorized_source",

            video_id="BASELINE_001",

            video_url=(
                "https://example.com/baseline"
            ),

            duration_seconds=600,

            status="baseline"
        )

        config = {

            "source_monitor": {

                "sources_file": str(source_file),

                "database_path": str(
                    root / "sources.db"
                )
            },

            "processing": {

                "enabled": True,

                "auto_enqueue": True,

                "database_path": str(
                    root / "processing.db"
                ),

                "default_priority": 100,

                "max_attempts": 3
            }
        }

        scheduler = ProcessingScheduler(

            config,

            registry=registry,

            queue=queue
        )

        result = scheduler.run_once()

        assert result.enqueued == 1

        assert result.unauthorized == 1

        passed_test(
            "Automatic source-to-queue scheduling"
        )

        scheduled = queue.get_job_by_video(
            "DISCOVERED_001"
        )

        assert scheduled is not None

        assert scheduled["detector"] == "v2"

        assert not scheduled["metadata_verified"]

        assert registry.get_video(
            "DISCOVERED_001"
        )["status"] == "queued"

        passed_test(
            "Source configuration and status synchronization"
        )

        assert queue.get_job_by_video(
            "DISCOVERED_002"
        ) is None

        assert queue.get_job_by_video(
            "BASELINE_001"
        ) is None

        passed_test(
            "Unauthorized and baseline exclusion"
        )

        result = scheduler.run_once()

        assert result.enqueued == 0

        passed_test(
            "Repeated scheduling is idempotent"
        )

        # Simulate a crash after queue insertion but
        # before the source registry status update.

        registry.update_video_status(

            "DISCOVERED_001",

            "discovered"
        )

        result = scheduler.run_once()

        assert result.enqueued == 0

        assert result.reconciled == 1

        assert registry.get_video(
            "DISCOVERED_001"
        )["status"] == "queued"

        passed_test(
            "Crash reconciliation between databases"
        )

        reopened = ProcessingQueue(

            root / "processing.db",

            clock=clock.now
        )

        assert reopened.stats() == queue.stats()

        assert reopened.job_exists(
            "DISCOVERED_001"
        )

        passed_test(
            "Persistent queue after application restart"
        )

        print("\nFINAL PROCESSING QUEUE STATISTICS")

        for key, value in reopened.stats().items():

            print(f"{key:25}: {value}")

    print("\n" + "=" * 60)

    print(f"ALL {passed} PHASE 19 TESTS PASSED")

    print("=" * 60)


if __name__ == "__main__":

    main()
