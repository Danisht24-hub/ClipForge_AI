import argparse
import json
import logging

from pathlib import Path

import yaml

from pipeline.processing_queue import ProcessingQueue
from pipeline.processing_scheduler import ProcessingScheduler


def load_config(path):

    with Path(path).open(
        "r",
        encoding="utf-8"
    ) as file:

        config = yaml.safe_load(file)

    if not isinstance(config, dict):

        raise ValueError(
            "Invalid configuration."
        )

    return config


def print_json(data):

    print(
        json.dumps(
            data,
            indent=4,
            ensure_ascii=False
        )
    )


def show_stats(queue):

    print("\n" + "=" * 60)

    print("CLIPFORGE AI - PROCESSING QUEUE")

    print("=" * 60)

    for key, value in queue.stats().items():

        print(f"{key:25}: {value}")

    print("=" * 60)


def show_jobs(
    queue,
    status=None,
    limit=100
):

    jobs = queue.get_jobs(
        status=status,
        limit=limit
    )

    if not jobs:

        print("No matching jobs.")

        return

    for job in jobs:

        print("-" * 60)

        print(f"Job ID      : {job['id']}")

        print(f"Video ID    : {job['video_id']}")

        print(f"Title       : {job['title']}")

        print(f"Status      : {job['status']}")

        print(f"Priority    : {job['priority']}")

        print(f"Category    : {job['category']}")

        print(f"Detector    : {job['detector']}")

        print(
            f"Attempts    : "
            f"{job['attempts']}/{job['max_attempts']}"
        )

        print(
            f"Verified    : "
            f"{job['metadata_verified']}"
        )

        print(f"Worker      : {job['worker_id']}")

        print(
            f"Next Attempt: "
            f"{job['next_attempt_at']}"
        )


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
            "ClipForge AI Processing Queue Manager"
        )
    )

    parser.add_argument(

        "--config",

        default="config.yaml"
    )

    commands = parser.add_subparsers(

        dest="command",

        required=True
    )

    commands.add_parser("stats")

    list_parser = commands.add_parser("list")

    list_parser.add_argument(

        "--status",

        choices=sorted(
            ProcessingQueue.VALID_STATUSES
        )
    )

    list_parser.add_argument(

        "--limit",

        type=int,

        default=100
    )

    show_parser = commands.add_parser("show")

    show_parser.add_argument(
        "job_id",
        type=int
    )

    enqueue_parser = commands.add_parser(
        "enqueue"
    )

    enqueue_parser.add_argument(

        "--execute",

        action="store_true"
    )

    cancel_parser = commands.add_parser(
        "cancel"
    )

    cancel_parser.add_argument(
        "job_id",
        type=int
    )

    retry_parser = commands.add_parser(
        "retry"
    )

    retry_parser.add_argument(
        "job_id",
        type=int
    )

    priority_parser = commands.add_parser(
        "priority"
    )

    priority_parser.add_argument(
        "job_id",
        type=int
    )

    priority_parser.add_argument(
        "value",
        type=int
    )

    recovery_parser = commands.add_parser(
        "recover"
    )

    recovery_parser.add_argument(

        "--execute",

        action="store_true"
    )

    recovery_parser.add_argument(

        "--confirm-worker-stopped",

        action="store_true"
    )

    args = parser.parse_args()

    config = load_config(
        args.config
    )

    settings = config.get(
        "processing",
        {}
    )

    queue = ProcessingQueue(
        settings.get(
            "database_path",
            "database/processing_queue.db"
        )
    )

    if args.command == "stats":

        show_stats(queue)

    elif args.command == "list":

        show_jobs(

            queue,

            status=args.status,

            limit=args.limit
        )

    elif args.command == "show":

        job = queue.get_job(
            args.job_id
        )

        if job is None:

            print("Job not found.")

            raise SystemExit(1)

        print_json(job)

    elif args.command == "enqueue":

        if not args.execute:

            print(
                "No jobs created. "
                "Use enqueue --execute to schedule jobs."
            )

            return

        scheduler = ProcessingScheduler(
            config,
            queue=queue
        )

        result = scheduler.run_once(
            force=True
        )

        print_json(
            result.to_dict()
        )

        if result.errors:

            raise SystemExit(1)

    elif args.command == "cancel":

        success = queue.cancel_job(
            args.job_id
        )

        print(
            "Job cancelled."
            if success
            else "Job cannot be cancelled."
        )

    elif args.command == "retry":

        success = queue.retry_job(
            args.job_id
        )

        print(
            "Job reset for retry."
            if success
            else "Job cannot be retried."
        )

    elif args.command == "priority":

        success = queue.update_priority(
            args.job_id,
            args.value
        )

        print(
            "Priority updated."
            if success
            else "Priority cannot be updated."
        )

    elif args.command == "recover":

        timeout = settings.get(
            "stale_job_timeout_seconds",
            180
        )

        if not args.execute:

            jobs = queue.get_stale_jobs(
                timeout
            )

            print_json([
                {
                    "job_id": job["id"],
                    "worker_id": job["worker_id"],
                    "heartbeat_at": job["heartbeat_at"]
                }
                for job in jobs
            ])

            print(
                "Preview only. No jobs changed."
            )

            return

        if not args.confirm_worker_stopped:

            parser.error(
                "Recovery requires "
                "--confirm-worker-stopped."
            )

        recovered = queue.recover_stale_jobs(

            stale_after_seconds=timeout,

            retry_delay_seconds=settings.get(
                "retry_delay_seconds",
                60
            ),

            max_retry_delay_seconds=settings.get(
                "max_retry_delay_seconds",
                900
            ),

            confirmed_worker_stopped=True
        )

        print_json(recovered)


if __name__ == "__main__":

    main()