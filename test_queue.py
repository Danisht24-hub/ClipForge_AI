import argparse
import json

from pathlib import Path

from pipeline.publishing_queue import PublishingQueue


def main():

    parser = argparse.ArgumentParser(
        description="ClipForge AI Publishing Queue"
    )

    parser.add_argument(
        "--metadata",
        help="Publishing metadata JSON file"
    )

    parser.add_argument(
        "--list",
        action="store_true"
    )

    parser.add_argument(
        "--stats",
        action="store_true"
    )

    parser.add_argument(
        "--status",
        default=None
    )

    parser.add_argument(
        "--approve",
        type=int
    )

    parser.add_argument(
        "--reject",
        type=int
    )

    parser.add_argument(
        "--auto-approve",
        action="store_true"
    )

    args = parser.parse_args()

    queue = PublishingQueue()

    print("=" * 65)
    print("CLIPFORGE AI — PUBLISHING QUEUE")
    print("=" * 65)

    # Import publishing metadata

    if args.metadata:

        metadata_path = Path(args.metadata)

        with open(
            metadata_path,
            encoding="utf-8"
        ) as file:

            metadata = json.load(file)

        result = queue.add_all(
            metadata,
            auto_approve=args.auto_approve
        )

        print("\nImport results:")

        print(
            json.dumps(result, indent=4)
        )

    # Approve a clip

    if args.approve is not None:

        success = queue.approve_clip(
            args.approve
        )

        print(
            f"Approval successful: {success}"
        )

    # Reject a clip

    if args.reject is not None:

        success = queue.reject_clip(
            args.reject
        )

        print(
            f"Rejection successful: {success}"
        )

    # Display queued clips

    if args.list:

        clips = queue.get_clips(
            args.status
        )

        print(f"\nTotal clips: {len(clips)}")

        for clip in clips:

            print("-" * 65)

            print(f"Queue ID: {clip['id']}")
            print(f"Clip ID: {clip['clip_id']}")
            print(f"Title: {clip['title']}")
            print(f"Category: {clip['category']}")
            print(f"Status: {clip['status']}")
            print(f"Duration: {clip['duration']}")
            print(f"Score: {clip['highlight_score']}")
            print(f"Path: {clip['video_path']}")

    # Display statistics

    if args.stats:

        print("\nQUEUE STATISTICS")
        print("-" * 65)

        statistics = queue.get_statistics()

        for key, value in statistics.items():

            print(f"{key:20s}: {value}")


if __name__ == "__main__":

    main()