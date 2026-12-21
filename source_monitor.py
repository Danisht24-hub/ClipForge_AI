import argparse
import logging

from pathlib import Path

import yaml

from pipeline.source_monitor_worker import (
    SourceMonitorWorker
)


def load_config(config_path):

    path = Path(config_path)

    if not path.exists():

        raise FileNotFoundError(
            f"Configuration not found: {path}"
        )

    with path.open(
        "r", encoding="utf-8"
    ) as file:

        config = yaml.safe_load(file)

    if not isinstance(config, dict):

        raise ValueError(
            "Invalid configuration file."
        )

    return config


def setup_logging():

    log_directory = Path("logs")

    log_directory.mkdir(
        parents=True,
        exist_ok=True
    )

    logging.basicConfig(

        level=logging.INFO,

        format=(
            "%(asctime)s | "
            "%(levelname)-8s | "
            "%(message)s"
        ),

        handlers=[

            logging.StreamHandler(),

            logging.FileHandler(

                log_directory / "source_monitor.log",

                encoding="utf-8"

            )

        ]

    )


def show_statistics(worker):

    print("\n" + "=" * 60)

    print("CLIPFORGE AI - SOURCE REGISTRY STATISTICS")

    print("=" * 60)

    statistics = worker.get_statistics()

    for key, value in statistics.items():

        print(f"{key:25}: {value}")

    print("=" * 60)


def main():

    parser = argparse.ArgumentParser(

        description=(
            "ClipForge AI Automatic Source Monitor"
        )

    )

    parser.add_argument(

        "--config",

        default="config.yaml",

        help="Path to main configuration"

    )

    mode = parser.add_mutually_exclusive_group(
        required=True
    )

    mode.add_argument(

        "--run-once",

        action="store_true",

        help="Execute one monitoring cycle"

    )

    mode.add_argument(

        "--continuous",

        action="store_true",

        help="Run continuously"

    )

    mode.add_argument(

        "--stats",

        action="store_true",

        help="Display registry statistics"

    )

    parser.add_argument(

        "--force",

        action="store_true",

        help="Ignore source scheduling intervals"

    )

    args = parser.parse_args()

    if args.force and not args.run_once:

        parser.error(
            "--force requires --run-once"
        )

    setup_logging()

    config = load_config(
        args.config
    )

    from pipeline.channel_lifecycle import resolve_config_paths
    config = resolve_config_paths(Path.cwd(), config)
    worker = SourceMonitorWorker(
        config
    )
    worker.live_config_path = Path(args.config).resolve()

    print("=" * 60)

    print("CLIPFORGE AI - AUTOMATIC SOURCE MONITOR")

    print("=" * 60)

    if args.stats:

        show_statistics(worker)

    elif args.run_once:

        results = worker.run_once(
            force=args.force
        )

        show_statistics(worker)

        if any(
            not result.success
            for result in results
        ):

            raise SystemExit(1)

    elif args.continuous:

        worker.run_continuous()


if __name__ == "__main__":

    main()