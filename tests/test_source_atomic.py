from pathlib import Path
from tempfile import TemporaryDirectory

from pipeline.source_registry import SourceRegistry


def make_video(video_id, status="baseline"):

    return {
        "video_id": video_id,
        "platform": "youtube",
        "title": f"Video {video_id}",
        "video_url": f"https://example.com/{video_id}",
        "duration_seconds": 600,
        "status": status
    }


def main():

    print("=" * 60)
    print("CLIPFORGE AI - ATOMIC REGISTRY TEST")
    print("=" * 60)

    with TemporaryDirectory() as directory:

        registry = SourceRegistry(
            Path(directory) / "test.db"
        )

        registry.register_source(
            source_id="test_source",
            source_name="Test Source",
            channel_id="TEST_CHANNEL"
        )

        print("\n[TEST 1] Transaction rollback")

        videos = [
            make_video("VIDEO_001"),
            make_video("VIDEO_002"),
            make_video("VIDEO_003", "invalid_status")
        ]

        try:

            registry.register_batch(
                "test_source",
                videos,
                initialize=True
            )

        except ValueError:

            pass

        else:

            raise AssertionError(
                "Invalid transaction was accepted."
            )

        assert registry.stats()["total_videos"] == 0

        assert not registry.is_initialized(
            "test_source"
        )

        assert registry.get_source(
            "test_source"
        )["last_checked_at"] is None

        print("PASS: Failed transaction fully rolled back.")

        print("\n[TEST 2] Successful batch registration")

        videos = [
            make_video("VIDEO_001"),
            make_video("VIDEO_002"),
            make_video("VIDEO_003")
        ]

        result = registry.register_batch(
            "test_source",
            videos,
            initialize=True
        )

        assert len(result["inserted"]) == 3

        assert registry.stats()["total_videos"] == 3

        assert registry.is_initialized(
            "test_source"
        )

        print("PASS: Batch committed successfully.")

        print("\n[TEST 3] Batch duplicate detection")

        result = registry.register_batch(
            "test_source",
            videos
        )

        assert len(result["inserted"]) == 0

        assert len(result["known"]) == 3

        assert registry.stats()["total_videos"] == 3

        print("PASS: Duplicate entries prevented.")

        print("\n[TEST 4] Mixed batch")

        result = registry.register_batch(
            "test_source",
            [
                make_video("VIDEO_001"),
                make_video("VIDEO_004", "discovered")
            ]
        )

        assert len(result["inserted"]) == 1

        assert len(result["known"]) == 1

        assert registry.stats()["total_videos"] == 4

        print("PASS: Mixed batch handled correctly.")

        print("\n[TEST 5] Persistence")

        reopened = SourceRegistry(
            registry.database_path
        )

        assert reopened.stats()["total_videos"] == 4

        assert reopened.is_initialized(
            "test_source"
        )

        print("PASS: Committed data persisted.")

    print("\n" + "=" * 60)
    print("ALL ATOMIC REGISTRY TESTS PASSED")
    print("=" * 60)


if __name__ == "__main__":

    main()