import argparse
import json

import yaml

from pipeline.video_ingestion import VideoIngestion


parser = argparse.ArgumentParser()

parser.add_argument(
    "--url",
    required=True
)

parser.add_argument(
    "--info-only",
    action="store_true"
)

args = parser.parse_args()


with open(
    "config.yaml",
    encoding="utf-8"
) as file:

    config = yaml.safe_load(file)


ingestion = VideoIngestion(
    config["ingestion"]
)


if args.info_only:

    info = ingestion.get_video_info(
        args.url
    )

    print(
        json.dumps(
            info,
            indent=4,
            ensure_ascii=False
        )
    )

else:

    video_path, source_info = ingestion.download(
        args.url
    )

    print("\n" + "=" * 60)

    print("VIDEO INGESTION COMPLETED")

    print("=" * 60)

    print(f"Video: {video_path}")

    print(
        f"Title: {source_info['title']}"
    )

    print(
        f"Uploader: {source_info['uploader']}"
    )
