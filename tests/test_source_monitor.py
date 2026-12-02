from pathlib import Path
from tempfile import TemporaryDirectory

from pipeline.source_config import SourceConfig

from pipeline.source_registry import SourceRegistry

from pipeline.youtube_discovery import DiscoveredVideo

from pipeline.source_monitor import SourceMonitor


class MockDiscoveryEngine:

    def __init__(self):

        self.videos = []

        self.should_fail = False

    def discover(
        self,
        source,
        **kwargs
    ):

        if self.should_fail:

            raise RuntimeError(
                "Simulated network failure."
            )

        return list(self.videos)


def make_video(
    video_id,
    duration=600,
    is_live=False,
    availability=None
):

    return DiscoveredVideo(

        source_id="test_source",

        video_id=video_id,

        title=f"Test Video {video_id}",

        video_url=(
            "https://www.youtube.com/watch"
            f"?v={video_id}"
        ),

        channel_id="TEST_CHANNEL_001",

        channel_name="Test Channel",

        duration_seconds=duration,

        is_live=is_live,

        availability=availability

    )


def print_result(result):

    for key, value in result.to_dict().items():

        print(f"{key:20}: {value}")


def main():

    print("=" * 60)

    print("CLIPFORGE AI - SOURCE MONITOR TEST")

    print("=" * 60)

    with TemporaryDirectory() as directory:

        database_path = (
            Path(directory)
            / "monitor_test.db"
        )

        registry = SourceRegistry(
            database_path
        )

        discovery = MockDiscoveryEngine()

        source = SourceConfig(

            id="test_source",

            name="Test Channel",

            enabled=True,

            channel_id="TEST_CHANNEL_001",

            reuse_authorized=True,

            min_duration_seconds=120,

            max_duration_seconds=3600

        )

        monitor = SourceMonitor(

            registry=registry,

            discovery_engine=discovery,

            first_run_policy="baseline"

        )

        # ======================================
        # TEST 1 - FIRST RUN BASELINE
        # ======================================

        print("\n[TEST 1] First monitoring cycle")

        discovery.videos = [

            make_video("VIDEO_001"),

            make_video("VIDEO_002"),

            make_video("VIDEO_003")

        ]

        result = monitor.check_source(source)

        print_result(result)

        assert result.success

        assert result.first_run

        assert result.baseline == 3

        assert result.new == 0

        print("\nPASS: Initial baseline established.")

        # ======================================
        # TEST 2 - DUPLICATE DETECTION
        # ======================================

        print("\n[TEST 2] Repeated monitoring cycle")

        result = monitor.check_source(source)

        print_result(result)

        assert result.success

        assert not result.first_run

        assert result.known == 3

        assert result.new == 0

        print("\nPASS: Existing videos ignored.")

        # ======================================
        # TEST 3 - NEW VIDEO
        # ======================================

        print("\n[TEST 3] New video detected")

        discovery.videos.append(

            make_video("VIDEO_004")

        )

        result = monitor.check_source(source)

        print_result(result)

        assert result.success

        assert result.new == 1

        assert result.eligible == 1

        video = registry.get_video("VIDEO_004")

        assert video["status"] == "discovered"

        print("\nPASS: New eligible video registered.")

        # ======================================
        # TEST 4 - DURATION FILTER
        # ======================================

        print("\n[TEST 4] Duration filtering")

        discovery.videos.append(

            make_video(
                "VIDEO_005",
                duration=30
            )

        )

        result = monitor.check_source(source)

        assert result.success

        assert result.skipped == 1

        video = registry.get_video("VIDEO_005")

        assert video["status"] == "skipped"

        print("PASS: Short-duration video skipped.")

        # ======================================
        # TEST 5 - ACTIVE LIVESTREAM
        # ======================================

        print("\n[TEST 5] Active livestream filtering")

        discovery.videos.append(

            make_video(

                "VIDEO_006",

                is_live=True

            )

        )

        result = monitor.check_source(source)

        assert result.success

        assert result.skipped == 1

        video = registry.get_video("VIDEO_006")

        assert video["status"] == "skipped"

        print("PASS: Active livestream skipped.")

        # ======================================
        # TEST 6 - RESTRICTED CONTENT
        # ======================================

        print("\n[TEST 6] Availability filtering")

        discovery.videos.append(

            make_video(

                "VIDEO_007",

                availability="private"

            )

        )

        result = monitor.check_source(source)

        assert result.success

        assert result.skipped == 1

        print("PASS: Restricted video skipped.")

        # ======================================
        # TEST 7 - AUTHORIZATION
        # ======================================

        print("\n[TEST 7] Authorization filtering")

        unauthorized_source = SourceConfig(

            id="test_source",

            name="Test Channel",

            enabled=True,

            channel_id="TEST_CHANNEL_001",

            reuse_authorized=False

        )

        discovery.videos.append(

            make_video("VIDEO_008")

        )

        result = monitor.check_source(

            unauthorized_source

        )

        assert result.success

        assert result.eligible == 0

        assert result.skipped == 1

        print("PASS: Unauthorized content skipped.")

        # ======================================
        # TEST 8 - NETWORK FAILURE
        # ======================================

        print("\n[TEST 8] Discovery failure handling")

        previous_check = registry.get_source(

            source.id

        )["last_checked_at"]

        discovery.should_fail = True

        result = monitor.check_source(source)

        assert not result.success

        assert result.error is not None

        assert registry.get_source(

            source.id

        )["last_checked_at"] == previous_check

        discovery.should_fail = False

        print("PASS: Discovery failure handled.")

        # ======================================
        # TEST 9 - RESTART PERSISTENCE
        # ======================================

        print("\n[TEST 9] Monitoring after restart")

        reopened_registry = SourceRegistry(

            database_path

        )

        restarted_monitor = SourceMonitor(

            registry=reopened_registry,

            discovery_engine=discovery

        )

        result = restarted_monitor.check_source(

            source

        )

        assert result.success

        assert result.new == 0

        assert result.known == 8

        print("PASS: Monitoring state survived restart.")

        # ======================================
        # FINAL STATISTICS
        # ======================================

        print("\n" + "=" * 60)

        print("FINAL REGISTRY STATISTICS")

        print("=" * 60)

        statistics = registry.stats()

        for key, value in statistics.items():

            print(f"{key:25}: {value}")

        assert statistics["total_videos"] == 8

        assert statistics["baseline"] == 3

        assert statistics["discovered"] == 1

        assert statistics["skipped"] == 4

    print("\n" + "=" * 60)

    print("ALL SOURCE MONITOR TESTS PASSED")

    print("=" * 60)


if __name__ == "__main__":

    main()