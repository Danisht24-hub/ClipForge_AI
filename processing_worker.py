import argparse
import logging

from pipeline.processing_worker import ProcessingWorker


def main():

    logging.basicConfig(

        level=logging.INFO,

        format=(
            "%(asctime)s | "
            "%(levelname)-8s | "
            "%(message)s"
        )
    )

    parser = argparse.ArgumentParser(

        description=(
            "ClipForge AI Automatic Processing Worker"
        )
    )

    parser.add_argument(

        "--config",

        default="config.yaml"
    )

    modes = parser.add_mutually_exclusive_group(
        required=True
    )

    modes.add_argument(

        "--run-once",

        action="store_true"
    )

    modes.add_argument(

        "--continuous",

        action="store_true"
    )

    modes.add_argument(

        "--stats",

        action="store_true"
    )

    args = parser.parse_args()

    worker = ProcessingWorker(
        args.config
    )

    if args.stats:

        print("=" * 60)

        print("CLIPFORGE AI - PROCESSING WORKER")

        print("=" * 60)

        for key, value in worker.queue.stats().items():

            print(f"{key:25}: {value}")

        return 0

    if args.run_once:

        outcome = worker.run_once()

        print(f"Worker outcome: {outcome}")

        return (
            0
            if outcome in {
                None,
                "completed"
            }
            else 1
        )

    if args.continuous:

        worker.run_continuous()

    return 0


if __name__ == "__main__":

    raise SystemExit(main())