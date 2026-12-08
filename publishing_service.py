import argparse

from pathlib import Path

import yaml

from pipeline.publishing_worker import PublishingWorker


def main():

    parser = argparse.ArgumentParser(
        description="ClipForge AI Publishing Service"
    )

    parser.add_argument(
        "--config",
        default="config.yaml"
    )

    modes = parser.add_mutually_exclusive_group(
        required=True
    )

    modes.add_argument(
        "--continuous",
        action="store_true"
    )

    modes.add_argument(
        "--run-once",
        action="store_true"
    )

    modes.add_argument(
        "--stats",
        action="store_true"
    )

    args = parser.parse_args()

    config = yaml.safe_load(
        Path(args.config).read_text(
            encoding="utf-8"
        )
    )

    settings = config.get("publishing", {})

    worker = PublishingWorker(config)
    worker.live_config_path=Path(args.config).resolve()

    if args.stats:

        print("=" * 60)
        print("PUBLISHING QUEUE")
        print("=" * 60)

        for key, value in worker.queue.get_statistics().items():

            print(f"{key:30}: {value}")

        print("\nUPLOAD RECOVERY")

        for key, value in worker.recovery.stats().items():

            print(f"{key:30}: {value}")

        return 0

    execute = (
        settings.get("enabled", False) is True
        and settings.get("auto_upload", False) is True
    )

    maintenance = settings.get('enabled') is True and config.get('lifecycle',{}).get('cleanup') is True
    if args.run_once:

        result = worker.process_once(
            execute=execute, maintenance=maintenance
        )

        print(f"Publishing outcome: {result}")

    elif args.continuous:

        worker.run_continuously(
            execute=execute, maintenance=maintenance
        )

    return 0


if __name__ == "__main__":

    raise SystemExit(main())