import argparse
from pathlib import Path
import yaml

from pipeline.publishing_worker import PublishingWorker


def main():

    print("=" * 65)
    print("CLIPFORGE AI — AUTONOMOUS PUBLISHING WORKER")
    print("=" * 65)

    parser = argparse.ArgumentParser(
        description="ClipForge AI Autonomous Publishing Worker"
    )

    mode = parser.add_mutually_exclusive_group(
        required=True
    )

    mode.add_argument(
        "--run-once",
        action="store_true"
    )

    mode.add_argument(
        "--continuous",
        action="store_true"
    )

    parser.add_argument(
        "--execute",
        action="store_true",
        help="Enable actual private uploads"
    )

    args = parser.parse_args()

    print("[INFO] Loading configuration")

    with open("config.yaml", encoding="utf-8") as file:

        config = yaml.safe_load(file)

    print("[INFO] Initializing publishing worker")

    worker = PublishingWorker(config)
    worker.live_config_path=Path("config.yaml").resolve()

    if args.execute:

        print("Mode: ACTUAL PRIVATE UPLOADS")

    else:

        print("Mode: DRY RUN")

    if args.continuous:

        worker.run_continuously(
            execute=args.execute
        )

    else:

        worker.process_once(
            execute=args.execute
        )


if __name__ == "__main__":

    main()