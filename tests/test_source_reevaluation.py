from pathlib import Path
from tempfile import TemporaryDirectory
from dataclasses import replace

from pipeline.source_config import SourceConfig
from pipeline.source_registry import SourceRegistry
from pipeline.youtube_discovery import DiscoveredVideo
from pipeline.source_monitor import SourceMonitor


class MockDiscoveryEngine:

    def __init__(self):

        self.videos = []

    def discover(self, source, **kwargs):

        return list(self.videos)


def main():

    print("=" * 60)
    print("CLIPFORGE AI - VIDEO RE-EVALUATION TEST")
    print("=" * 60)

    with TemporaryDirectory() as directory:

        registry = SourceRegistry(
            Path(directory) / "test.db"
        )

        discovery = MockDiscoveryEngine()

        source = SourceConfig(
            id="test_source",
            name="Test Source",
            enabled=True,
            channel_id="TEST_CHANNEL",
            reuse_authorized=True
        )

        monitor = SourceMonitor(
            registry=registry,
            discovery_engine=discovery,
            discover_livestreams=True
        )

        # Establish initial baseline.

        result = monitor.check_source(source)

        assert result.success

        # TEST 1 - Active livestream.

        print("\n[TEST 1] Active livestream")

        livestream = DiscoveredVideo(
            source_id="test_source",
            video_id="VIDEO_001",
            title="Test Livestream",
            video_url="https://example.com/video1",
            channel_id="TEST_CHANNEL",
            duration_seconds=None,
            is_live=True,
            live_status="is_live"
        )

        discovery.videos = [livestream]

        result = monitor.check_source(source)

        assert result.success
        assert result.skipped == 1

        assert registry.get_video(
            "VIDEO_001"
        )["status"] == "skipped"

        print("PASS: Active livestream skipped.")

        # TEST 2 - Livestream completes.

        print("\n[TEST 2] Livestream recovery")

        finished_stream = replace(
            livestream,
            duration_seconds=3600,
            is_live=False,
            was_live=True,
            live_status="was_live"
        )

        discovery.videos = [finished_stream]

        result = monitor.check_source(source)

        assert result.success
        assert result.reevaluated == 1
        assert result.recovered == 1

        assert registry.get_video(
            "VIDEO_001"
        )["status"] == "discovered"

        print("PASS: Finished livestream recovered.")

        # TEST 3 - Missing duration.

        print("\n[TEST 3] Missing duration")

        incomplete_video = DiscoveredVideo(
            source_id="test_source",
            video_id="VIDEO_002",
            title="Incomplete Video",
            video_url="https://example.com/video2",
            channel_id="TEST_CHANNEL",
            duration_seconds=None
        )

        discovery.videos.append(
            incomplete_video
        )

        result = monitor.check_source(source)

        assert result.success
        assert result.skipped == 1

        print("PASS: Incomplete metadata handled.")

        # TEST 4 - Duration becomes available.

        print("\n[TEST 4] Metadata recovery")

        discovery.videos[1] = replace(
            incomplete_video,
            duration_seconds=1200
        )

        result = monitor.check_source(source)

        assert result.success
        assert result.recovered == 1

        assert registry.get_video(
            "VIDEO_002"
        )["status"] == "discovered"

        print("PASS: Video recovered after metadata update.")

        # TEST 5 - Permanent exclusion.

        print("\n[TEST 5] Permanent exclusion")

        short_video = replace(
            incomplete_video,
            video_id="VIDEO_003",
            video_url="https://example.com/video3",
            duration_seconds=30
        )

        discovery.videos.append(short_video)

        result = monitor.check_source(source)

        assert result.success
        assert result.skipped == 1

        discovery.videos[2] = replace(
            short_video,
            duration_seconds=600
        )

        result = monitor.check_source(source)

        assert result.success
        assert result.recovered == 0

        assert registry.get_video(
            "VIDEO_003"
        )["status"] == "skipped"

        print("PASS: Permanent exclusion preserved.")

        # Final statistics.

        print("\nFINAL STATISTICS")

        for key, value in registry.stats().items():

            print(f"{key:25}: {value}")

    print("\n" + "=" * 60)
    print("ALL VIDEO RE-EVALUATION TESTS PASSED")
    print("=" * 60)


if __name__ == "__main__":

    main()