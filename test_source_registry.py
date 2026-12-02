from pathlib import Path
from tempfile import TemporaryDirectory

from pipeline.source_registry import SourceRegistry


def main():

    print("=" * 60)
    print("CLIPFORGE AI - SOURCE REGISTRY TEST")
    print("=" * 60)

    with TemporaryDirectory() as temp_directory:

        database_path = (
            Path(temp_directory)
            / "source_registry_test.db"
        )

        registry = SourceRegistry(database_path)

        # ==========================================
        # TEST 1 - SOURCE REGISTRATION
        # ==========================================

        print("\n[TEST 1] Source registration")

        registry.register_source(

            source_id="test_gaming",

            source_name="Test Gaming Channel",

            platform="youtube",

            channel_id="TEST_CHANNEL_001"

        )

        source = registry.get_source("test_gaming")

        assert source is not None

        assert source["source_name"] == "Test Gaming Channel"

        print("PASS: Source registered successfully.")

        # ==========================================
        # TEST 2 - INITIALIZATION
        # ==========================================

        print("\n[TEST 2] Source initialization")

        assert not registry.is_initialized("test_gaming")

        registry.mark_initialized("test_gaming")

        assert registry.is_initialized("test_gaming")

        print("PASS: Initialization state saved.")

        # ==========================================
        # TEST 3 - BASELINE VIDEO
        # ==========================================

        print("\n[TEST 3] Baseline video registration")

        inserted = registry.register_video(

            source_id="test_gaming",

            video_id="VIDEO_001",

            title="Existing Video",

            video_url="https://example.com/video001",

            duration_seconds=600,

            status="baseline"

        )

        assert inserted is True

        print("PASS: Baseline video registered.")

        # ==========================================
        # TEST 4 - NEW VIDEO
        # ==========================================

        print("\n[TEST 4] New video registration")

        inserted = registry.register_video(

            source_id="test_gaming",

            video_id="VIDEO_002",

            title="New Video",

            video_url="https://example.com/video002",

            duration_seconds=900,

            status="discovered"

        )

        assert inserted is True

        print("PASS: New video registered.")

        # ==========================================
        # TEST 5 - DUPLICATE DETECTION
        # ==========================================

        print("\n[TEST 5] Duplicate detection")

        duplicate = registry.register_video(

            source_id="test_gaming",

            video_id="VIDEO_002",

            title="Duplicate Video",

            video_url="https://example.com/video002"

        )

        assert duplicate is False

        assert registry.video_exists("VIDEO_002")

        original = registry.get_video("VIDEO_002")

        assert original["title"] == "New Video"

        print("PASS: Duplicate video correctly ignored.")

        # ==========================================
        # TEST 6 - STATUS UPDATE
        # ==========================================

        print("\n[TEST 6] Video status update")

        updated = registry.update_video_status(

            video_id="VIDEO_002",

            status="queued"

        )

        assert updated is True

        video = registry.get_video("VIDEO_002")

        assert video["status"] == "queued"

        print("PASS: Video status updated.")

        # ==========================================
        # TEST 7 - FILTERING
        # ==========================================

        print("\n[TEST 7] Video filtering")

        baseline_videos = registry.get_videos(
            status="baseline"
        )

        queued_videos = registry.get_videos(
            status="queued"
        )

        assert len(baseline_videos) == 1

        assert len(queued_videos) == 1

        print("PASS: Video filtering works.")

        # ==========================================
        # TEST 8 - TIMESTAMP
        # ==========================================

        print("\n[TEST 8] Last checked timestamp")

        registry.update_last_checked("test_gaming")

        source = registry.get_source("test_gaming")

        assert source["last_checked_at"] is not None

        print("PASS: Monitoring timestamp saved.")

        # ==========================================
        # TEST 9 - PERSISTENCE
        # ==========================================

        print("\n[TEST 9] Database persistence")

        reopened_registry = SourceRegistry(
            database_path
        )

        assert reopened_registry.video_exists(
            "VIDEO_001"
        )

        assert reopened_registry.video_exists(
            "VIDEO_002"
        )

        assert reopened_registry.is_initialized(
            "test_gaming"
        )

        print("PASS: Data survives database reopening.")

        # ==========================================
        # TEST 10 - VALIDATION
        # ==========================================

        print("\n[TEST 10] Status validation")

        try:

            registry.update_video_status(
                "VIDEO_002",
                "invalid_status"
            )

        except ValueError:

            print("PASS: Invalid status rejected.")

        else:

            raise AssertionError(
                "Invalid status was accepted."
            )

        # ==========================================
        # STATISTICS
        # ==========================================

        print("\n" + "=" * 60)

        print("SOURCE REGISTRY STATISTICS")

        print("=" * 60)

        statistics = registry.stats()

        for key, value in statistics.items():

            print(f"{key:25}: {value}")

        assert statistics["total_sources"] == 1

        assert statistics["total_videos"] == 2

        assert statistics["baseline"] == 1

        assert statistics["queued"] == 1

    print("\n" + "=" * 60)

    print("ALL SOURCE REGISTRY TESTS PASSED")

    print("=" * 60)


if __name__ == "__main__":

    main()
    