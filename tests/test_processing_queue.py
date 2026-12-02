from pathlib import Path
from tempfile import TemporaryDirectory

from pipeline.processing_queue import ProcessingQueue


def main():

    print("=" * 60)
    print("CLIPFORGE AI - PROCESSING QUEUE TEST")
    print("=" * 60)

    with TemporaryDirectory() as directory:

        database_path = (
            Path(directory) / "processing_test.db"
        )

        queue = ProcessingQueue(database_path)

        # TEST 1

        print("\n[TEST 1] Database initialization")

        assert queue.stats()["total_jobs"] == 0

        print("PASS: Empty queue initialized.")

        # TEST 2

        print("\n[TEST 2] Job creation")

        job_id = queue.add_job(

            source_id="test_gaming",

            video_id="VIDEO_001",

            video_url="https://example.com/video1",

            title="Test Gaming Video",

            category="gaming",

            detector="v1",

            max_clips=5,

            priority=100,

            reuse_authorized=True

        )

        assert job_id is not None

        job = queue.get_job(job_id)

        assert job["status"] == "pending"

        assert job["attempts"] == 0

        assert job["reuse_authorized"] is True

        print("PASS: Processing job created.")

        # TEST 3

        print("\n[TEST 3] Duplicate protection")

        duplicate = queue.add_job(

            source_id="test_gaming",

            video_id="VIDEO_001",

            video_url="https://example.com/video1",

            reuse_authorized=True

        )

        assert duplicate is None

        assert queue.stats()["total_jobs"] == 1

        print("PASS: Duplicate job prevented.")

        # TEST 4

        print("\n[TEST 4] Authorization enforcement")

        try:

            queue.add_job(

                source_id="test_source",

                video_id="UNAUTHORIZED",

                video_url="https://example.com/video2",

                reuse_authorized=False

            )

        except PermissionError:

            pass

        else:

            raise AssertionError(
                "Unauthorized job was accepted."
            )

        assert queue.stats()["total_jobs"] == 1

        print("PASS: Unauthorized content rejected.")

        # TEST 5

        print("\n[TEST 5] Multiple jobs")

        second_job = queue.add_job(

            source_id="test_podcast",

            video_id="VIDEO_002",

            video_url="https://example.com/video2",

            category="podcast",

            detector="v2",

            priority=200,

            reuse_authorized=True

        )

        third_job = queue.add_job(

            source_id="test_education",

            video_id="VIDEO_003",

            video_url="https://example.com/video3",

            category="educational",

            priority=50,

            reuse_authorized=True

        )

        assert queue.stats()["total_jobs"] == 3

        print("PASS: Multiple jobs registered.")

        # TEST 6

        print("\n[TEST 6] Priority ordering")

        jobs = queue.get_jobs(status="pending")

        assert jobs[0]["id"] == second_job

        assert jobs[1]["id"] == job_id

        assert jobs[2]["id"] == third_job

        print("PASS: Higher priority jobs appear first.")

        # TEST 7

        print("\n[TEST 7] Priority modification")

        assert queue.update_priority(
            third_job,
            300
        )

        jobs = queue.get_jobs(status="pending")

        assert jobs[0]["id"] == third_job

        print("PASS: Priority updated successfully.")

        # TEST 8

        print("\n[TEST 8] Metadata verification flag")

        assert queue.mark_metadata_verified(job_id)

        job = queue.get_job(job_id)

        assert job["metadata_verified"] is True

        print("PASS: Verification flag stored.")

        # TEST 9

        print("\n[TEST 9] Job cancellation")

        assert queue.cancel_job(second_job)

        job = queue.get_job(second_job)

        assert job["status"] == "cancelled"

        assert len(
            queue.get_jobs(status="pending")
        ) == 2

        print("PASS: Job cancelled successfully.")

        # TEST 10

        print("\n[TEST 10] Persistent storage")

        reopened = ProcessingQueue(database_path)

        assert reopened.stats()["total_jobs"] == 3

        assert reopened.job_exists("VIDEO_001")

        assert reopened.get_job(
            second_job
        )["status"] == "cancelled"

        assert reopened.get_job(
            third_job
        )["priority"] == 300

        print("PASS: Queue survived database reopening.")

        # TEST 11

        print("\n[TEST 11] Configuration validation")

        try:

            queue.add_job(

                source_id="invalid",

                video_id="VIDEO_INVALID",

                video_url="https://example.com/invalid",

                detector="v99",

                reuse_authorized=True

            )

        except ValueError:

            pass

        else:

            raise AssertionError(
                "Invalid detector was accepted."
            )

        print("PASS: Invalid configuration rejected.")

        # FINAL STATISTICS

        print("\n" + "=" * 60)

        print("PROCESSING QUEUE STATISTICS")

        print("=" * 60)

        statistics = reopened.stats()

        for key, value in statistics.items():

            print(f"{key:25}: {value}")

        assert statistics["total_jobs"] == 3

        assert statistics["pending"] == 2

        assert statistics["cancelled"] == 1

    print("\n" + "=" * 60)

    print("ALL PROCESSING QUEUE TESTS PASSED")

    print("=" * 60)


if __name__ == "__main__":

    main()
