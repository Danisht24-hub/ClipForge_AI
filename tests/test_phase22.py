from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timezone, timedelta

from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.application_lock import ApplicationLock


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
    print("CLIPFORGE AI - PHASE 22 TESTS")
    print("=" * 60)

    passed = 0

    def success(name):

        nonlocal passed

        passed += 1

        print(f"PASS [{passed:02}] {name}")

    with TemporaryDirectory() as directory:

        root = Path(directory)

        database = root / "publishing.db"

        clock = FakeClock()

        queue = PublishingQueue(database)

        recovery = UploadRecoveryManager(
            database_path=database,
            max_attempts=3,
            initial_delay=60,
            max_delay=900,
            clock=clock.now
        )

        def create_clip(number):

            path = root / f"clip_{number}.mp4"

            path.write_bytes(
                f"TEST_VIDEO_{number}".encode()
            )

            inserted = queue.add_clip(
                {
                    "clip_id": f"CLIP_{number}",
                    "video_path": str(path),
                    "title": f"Test Clip {number}",
                    "description": "Test clip",
                    "hashtags": ["#test"]
                },
                channel_id="default",
                auto_approve=True
            )

            assert inserted

            clip = queue.get_clips(
                status="approved"
            )[-1]

            return clip

        def begin(clip):

            assert queue.mark_uploading(
                clip["id"]
            )

            return recovery.begin_attempt(
                queue_id=clip["id"],
                stored_path=clip["video_path"],
                video_hash=clip["video_hash"],
                total_bytes=Path(
                    clip["video_path"]
                ).stat().st_size,
                destination_channel_id="TEST_CHANNEL"
            )

        def resume(clip):

            return recovery.begin_attempt(
                queue_id=clip["id"],
                stored_path=clip["video_path"],
                video_hash=clip["video_hash"],
                total_bytes=Path(
                    clip["video_path"]
                ).stat().st_size,
                destination_channel_id="TEST_CHANNEL"
            )

        # =====================================
        # DATABASE INITIALIZATION
        # =====================================

        assert recovery.stats()["total"] == 0

        success("Recovery database initialization")

        # =====================================
        # UPLOAD ATTEMPT
        # =====================================

        clip1 = create_clip(1)

        state = begin(clip1)

        assert state["state"] == "uploading"

        assert state["attempts"] == 1

        success("Persistent upload attempt")

        # =====================================
        # SESSION PERSISTENCE
        # =====================================

        session = (
            "https://example.com/upload/session1"
        )

        assert recovery.save_progress(
            clip1["id"],
            session,
            5
        )

        state = recovery.get_state(
            clip1["id"]
        )

        assert state["session_uri"] == session

        assert state["uploaded_bytes"] == 5

        success("Upload session and progress persistence")

        # =====================================
        # SESSION PRIVACY
        # =====================================

        records = recovery.get_states()

        assert "session_uri" not in records[0]

        assert records[0]["has_session"]

        success("Sensitive session URI hidden from listing")

        # =====================================
        # NETWORK FAILURE
        # =====================================

        status = recovery.record_failure(
            clip1["id"],
            "Simulated network interruption",
            retryable=True
        )

        assert status == "retry_wait"

        success("Recoverable upload interruption")

        assert not recovery.can_retry(
            clip1["id"]
        )

        assert recovery.seconds_until_retry(
            clip1["id"]
        ) == 60

        success("Persistent retry cooldown")

        # =====================================
        # APPLICATION RESTART
        # =====================================

        recovery = UploadRecoveryManager(
            database_path=database,
            max_attempts=3,
            initial_delay=60,
            max_delay=900,
            clock=clock.now
        )

        state = recovery.get_state(
            clip1["id"]
        )

        assert state["session_uri"] == session

        assert state["uploaded_bytes"] == 5

        assert state["attempts"] == 1

        success("Upload recovery survives application restart")

        # =====================================
        # RESUME UPLOAD
        # =====================================

        clock.advance(60)

        assert recovery.can_retry(
            clip1["id"]
        )

        state = resume(clip1)

        assert state["attempts"] == 2

        assert state["session_uri"] == session

        success("Existing resumable session restored")

        # =====================================
        # EXPONENTIAL BACKOFF
        # =====================================

        status = recovery.record_failure(
            clip1["id"],
            "Second network failure",
            retryable=True
        )

        assert status == "retry_wait"

        assert recovery.seconds_until_retry(
            clip1["id"]
        ) == 120

        success("Exponential retry backoff")

        # =====================================
        # SUCCESSFUL COMPLETION
        # =====================================

        clock.advance(120)

        state = resume(clip1)

        assert state["attempts"] == 3

        assert recovery.mark_completed(
            clip1["id"],
            "abcdefghijk"
        )

        state = recovery.get_state(
            clip1["id"]
        )

        assert state["state"] == "completed"

        assert state["session_uri"] is None

        success("Successful upload completion")

        completed_clip = queue.get_clip(
            clip1["id"]
        )

        assert completed_clip["status"] == "uploaded"

        assert completed_clip["youtube_video_id"] == (
            "abcdefghijk"
        )

        success("Atomic publishing queue synchronization")

        # =====================================
        # DUPLICATE PREVENTION
        # =====================================

        try:

            resume(clip1)

        except RuntimeError:

            pass

        else:

            raise AssertionError(
                "Completed upload was restarted."
            )

        success("Completed upload cannot be repeated")

        # =====================================
        # UNCERTAIN UPLOAD OUTCOME
        # =====================================

        clip2 = create_clip(2)

        begin(clip2)

        status = recovery.record_failure(
            clip2["id"],
            "Connection lost before response",
            retryable=True
        )

        assert status == (
            "reconciliation_required"
        )

        assert not recovery.can_retry(
            clip2["id"]
        )

        success("Uncertain upload blocks automatic retry")

        # =====================================
        # MANUAL RECONCILIATION
        # =====================================

        try:

            recovery.reconcile_confirmed_upload(
                clip2["id"],
                "ABCDEFGHIJK",
                confirmed=False
            )

        except RuntimeError:

            pass

        else:

            raise AssertionError(
                "Unconfirmed reconciliation accepted."
            )

        success("Manual confirmation required")

        assert recovery.reconcile_confirmed_upload(
            clip2["id"],
            "ABCDEFGHIJK",
            confirmed=True
        )

        assert queue.get_clip(
            clip2["id"]
        )["status"] == "uploaded"

        success("Confirmed upload reconciliation")

        # =====================================
        # INTERRUPTED WORKER
        # =====================================

        clip3 = create_clip(3)

        begin(clip3)

        assert recovery.save_progress(
            clip3["id"],
            "https://example.com/upload/session3",
            4
        )

        try:

            recovery.recover_interrupted(
                confirmed_worker_stopped=False
            )

        except RuntimeError:

            pass

        else:

            raise AssertionError(
                "Unsafe interrupted recovery accepted."
            )

        success("Interrupted recovery safety guard")

        recovered = recovery.recover_interrupted(
            confirmed_worker_stopped=True
        )

        assert len(recovered) == 1

        assert recovered[0]["state"] == "retry_wait"

        success("Interrupted worker recovery")

        # =====================================
        # ORPHANED RESERVATION
        # =====================================

        clip4 = create_clip(4)

        assert queue.mark_uploading(
            clip4["id"]
        )

        orphans = recovery.get_orphaned_uploads()

        assert len(orphans) == 1

        assert orphans[0]["id"] == clip4["id"]

        success("Orphaned upload detection")

        orphan_ids = recovery.recover_orphaned_uploads(
            confirmed_worker_stopped=True
        )

        assert clip4["id"] in orphan_ids

        state = recovery.get_state(
            clip4["id"]
        )

        assert state["state"] == (
            "reconciliation_required"
        )

        success("Orphaned upload recovery")

        # =====================================
        # FILE IDENTITY PROTECTION
        # =====================================

        clock.advance(60)

        try:

            recovery.begin_attempt(
                queue_id=clip3["id"],
                stored_path=clip3["video_path"],
                video_hash="CHANGED_HASH",
                total_bytes=Path(
                    clip3["video_path"]
                ).stat().st_size,
                destination_channel_id="TEST_CHANNEL"
            )

        except RuntimeError:

            pass

        else:

            raise AssertionError(
                "Changed video identity accepted."
            )

        success("Video identity change rejected")

        # =====================================
        # DESTINATION CHANNEL PROTECTION
        # =====================================

        try:

            recovery.begin_attempt(
                queue_id=clip3["id"],
                stored_path=clip3["video_path"],
                video_hash=clip3["video_hash"],
                total_bytes=Path(
                    clip3["video_path"]
                ).stat().st_size,
                destination_channel_id="WRONG_CHANNEL"
            )

        except RuntimeError:

            pass

        else:

            raise AssertionError(
                "Changed destination channel accepted."
            )

        success("Destination channel change rejected")

        # =====================================
        # DUPLICATE WORKER PROTECTION
        # =====================================

        lock_path = root / "publishing.lock"

        first = ApplicationLock(lock_path)

        second = ApplicationLock(lock_path)

        assert first.acquire()

        assert not second.acquire()

        first.release()

        assert second.acquire()

        second.release()

        success("Duplicate publishing worker protection")

        # =====================================
        # FINAL STATISTICS
        # =====================================

        print("\nUPLOAD RECOVERY STATISTICS")

        for key, value in recovery.stats().items():

            print(f"{key:30}: {value}")

        print("\nPUBLISHING QUEUE STATISTICS")

        for key, value in queue.get_statistics().items():

            print(f"{key:30}: {value}")

        assert recovery.stats()["completed"] == 2

        assert recovery.stats()["retry_wait"] == 1

        assert recovery.stats()[
            "reconciliation_required"
        ] == 1

        success("Final persistent recovery statistics")

    print("\n" + "=" * 60)

    print(f"ALL {passed} PHASE 22 TESTS PASSED")

    print("=" * 60)


if __name__ == "__main__":

    main()
