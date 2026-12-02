import argparse

from pipeline.source_config import SourceConfig

from pipeline.youtube_discovery import (
    YouTubeDiscoveryEngine
)


def run_offline_tests():

    print("\n[TEST 1] Channel URL normalization")

    source = SourceConfig(

        id="test_source",

        name="Test Channel",

        enabled=True,

        channel_url=(
            "https://www.youtube.com/@ExampleChannel"
        )

    )

    engine = YouTubeDiscoveryEngine()

    url = engine.build_channel_url(source)

    assert url == (
        "https://www.youtube.com/"
        "@ExampleChannel/videos"
    )

    print("PASS: Channel URL normalization.")

    print("\n[TEST 2] Channel tab selection")

    assert engine.build_channel_url(
        source,
        "shorts"
    ).endswith("/shorts")

    assert engine.build_channel_url(
        source,
        "streams"
    ).endswith("/streams")

    print("PASS: Channel tab selection.")

    print("\n[TEST 3] Publication date parsing")

    date = engine.parse_publication_date(
        {"upload_date": "20261201"}
    )

    assert date == "2026-12-01"

    assert engine.parse_publication_date(
        {}
    ) is None

    print("PASS: Publication date parsing.")

    print("\n[TEST 4] Invalid URL rejection")

    invalid_source = SourceConfig(

        id="invalid_source",

        name="Invalid Source",

        enabled=True,

        channel_url="https://example.com/channel"

    )

    try:

        engine.build_channel_url(invalid_source)

    except ValueError:

        print("PASS: Invalid URL rejected.")

    else:

        raise AssertionError(
            "Invalid URL was accepted."
        )

    print("\n[TEST 5] Metadata normalization")

    sample_entry = {

        "id": "ABCDEFGHIJK",

        "title": "Sample Video",

        "duration": 1200,

        "upload_date": "20261201",

        "live_status": "not_live",

    }

    video = engine._normalize_video(

        source,

        sample_entry,

        {"channel": "Example Channel"},

        "videos"

    )

    assert video.video_id == "ABCDEFGHIJK"

    assert video.duration_seconds == 1200

    assert video.is_live is False

    assert video.title == "Sample Video"

    print("PASS: Metadata normalization.")

    print("\n[TEST 6] Missing metadata")

    video = engine._normalize_video(

        source,

        {
            "id": "ABCDEFGHIJK",
            "title": "Incomplete Video"
        },

        {},

        "videos"

    )

    assert video.duration_seconds is None

    assert video.published_at is None

    print("PASS: Missing metadata handled.")

    print("\n[TEST 7] Shorts identification")

    short = engine._normalize_video(

        source,

        sample_entry,

        {},

        "shorts"

    )

    assert short.is_short is True

    print("PASS: Shorts identification.")

    print("\nALL OFFLINE DISCOVERY TESTS PASSED")


def run_live_test(channel_url, max_videos):

    print("\n" + "=" * 60)

    print("LIVE YOUTUBE DISCOVERY TEST")

    print("=" * 60)

    source = SourceConfig(

        id="live_test",

        name="Live Test Channel",

        enabled=True,

        channel_url=channel_url,

        reuse_authorized=False

    )

    engine = YouTubeDiscoveryEngine(

        max_videos=max_videos,

        request_timeout=30

    )

    videos = engine.discover(

        source,

        discover_videos=True,

        discover_shorts=False,

        discover_livestreams=False

    )

    print(f"\nDiscovered videos: {len(videos)}")

    for index, video in enumerate(
        videos,
        start=1
    ):

        print("\n" + "-" * 60)

        print(f"Video #{index}")

        print(f"ID           : {video.video_id}")

        print(f"Title        : {video.title}")

        print(f"URL          : {video.video_url}")

        print(f"Channel      : {video.channel_name}")

        print(f"Channel ID   : {video.channel_id}")

        print(f"Duration     : {video.duration_seconds}")

        print(f"Published    : {video.published_at}")

        print(f"Live Status  : {video.live_status}")

        print(f"Availability : {video.availability}")

    print("\n" + "=" * 60)

    print("LIVE DISCOVERY TEST COMPLETED")

    print("=" * 60)


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--channel",
        default=None
    )

    parser.add_argument(
        "--max-videos",
        type=int,
        default=5
    )

    args = parser.parse_args()

    print("=" * 60)

    print("CLIPFORGE AI - YOUTUBE DISCOVERY TEST")

    print("=" * 60)

    run_offline_tests()

    if args.channel:

        run_live_test(
            args.channel,
            args.max_videos
        )


if __name__ == "__main__":

    main()
