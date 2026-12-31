"""Standalone Instagram Reels Publishing Service for ClipForge AI."""
import argparse
from pathlib import Path
import yaml

from pipeline.instagram_publisher import InstagramPublishingWorker


def main():
    parser = argparse.ArgumentParser(description="ClipForge AI Instagram Reels Service")
    parser.add_argument("--config", default="config.yaml")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--continuous", action="store_true")
    modes.add_argument("--run-once", action="store_true")
    modes.add_argument("--stats", action="store_true")
    args = parser.parse_args()

    config_path = Path(args.config).resolve()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8-sig"))
    worker = InstagramPublishingWorker(config)
    worker.live_config_path = config_path

    if args.stats:
        print("=" * 60)
        print("INSTAGRAM UPLOADS")
        print("=" * 60)
        summary = worker.ledger.summary(worker.channel_id)
        for k, v in summary.get("counts", {}).items():
            print(f"{k:28}: {v}")
        return 0

    ig = config.get("instagram", {})
    execute = (ig.get("enabled") is True and ig.get("auto_upload") is True and ig.get("pause_uploads") is not True)
    if args.run_once:
        result = worker.process_once(execute=execute)
        print(f"Instagram publishing outcome: {result}")
    elif args.continuous:
        worker.run_continuously(execute=execute)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
