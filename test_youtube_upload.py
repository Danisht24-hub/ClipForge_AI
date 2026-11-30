import argparse
import json
import yaml

from pipeline.publishing_queue import PublishingQueue
from pipeline.youtube_uploader import YouTubeUploader


def main():

    parser = argparse.ArgumentParser(
        description="ClipForge AI YouTube Upload"
    )

    parser.add_argument(
        "--id",
        type=int,
        required=True,
        help="Publishing queue ID"
    )

    parser.add_argument(
        "--execute",
        action="store_true",
        help="Perform actual private upload"
    )

    args = parser.parse_args()

    with open("config.yaml", encoding="utf-8") as file:

        config = yaml.safe_load(file)

    queue = PublishingQueue(
        config.get("publishing", {}).get(
            "database_path",
            "database/publishing_queue.db"
        )
    )

    clip = queue.get_clip(args.id)

    if clip is None:

        raise RuntimeError(
            f"Queue ID {args.id} not found"
        )

    print("=" * 65)
    print("CLIPFORGE AI — YOUTUBE UPLOAD TEST")
    print("=" * 65)

    print(f"Queue ID: {clip['id']}")
    print(f"Title: {clip['title']}")
    print(f"Status: {clip['status']}")
    print(f"File: {clip['video_path']}")

    if clip["status"] != "approved":

        raise RuntimeError(
            "Clip must be approved before uploading"
        )

    if clip.get("youtube_video_id"):

        raise RuntimeError(
            "Clip already has a YouTube video ID"
        )

    uploader = YouTubeUploader(
        config["youtube"]
    )

    uploader.verify_file(clip)

    body = uploader.prepare_metadata(clip)

    print("\nUPLOAD METADATA")

    print(
        json.dumps(
            body,
            indent=4,
            ensure_ascii=False
        )
    )

    if not args.execute:

        print("\n[DRY RUN] No video uploaded.")

        return

    uploader.connect()

    if not queue.mark_uploading(args.id):

        raise RuntimeError(
            "Unable to reserve clip for upload"
        )

    try:

        result = uploader.upload(clip)

    except Exception as error:

        queue.mark_failed(
            args.id,
            str(error)
        )

        print(f"[UPLOAD FAILED] {error}")

        raise

    saved = queue.mark_uploaded(
        args.id,
        result["youtube_video_id"],
        result["youtube_url"]
    )

    if not saved:

        raise RuntimeError(
            "Upload succeeded but database update failed. "
            f"Recover using video ID: "
            f"{result['youtube_video_id']}"
        )

    print("\nUPLOAD RESULT")

    print(
        json.dumps(
            result,
            indent=4
        )
    )

    print("\n[SUCCESS] Database updated")


if __name__ == "__main__":

    main()
    