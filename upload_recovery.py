import argparse
import json

from pathlib import Path

import yaml

from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.application_lock import ApplicationLock


def main():

    parser = argparse.ArgumentParser(

        description="ClipForge AI Upload Recovery"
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

        "--state",

        choices=sorted(
            UploadRecoveryManager.VALID_STATES
        )
    )

    show_parser = commands.add_parser("show")

    show_parser.add_argument(

        "queue_id",

        type=int
    )

    recover_parser = commands.add_parser("recover")

    recover_parser.add_argument(

        "--execute",

        action="store_true"
    )

    recover_parser.add_argument(

        "--confirm-worker-stopped",

        action="store_true"
    )

    orphan_parser = commands.add_parser("orphans")

    orphan_parser.add_argument(
        "--execute",
        action="store_true"
    )

    orphan_parser.add_argument(
        "--confirm-worker-stopped",
        action="store_true"
    )

    reconcile_parser = commands.add_parser("reconcile")

    reconcile_parser.add_argument(
        "queue_id",
        type=int
    )

    reconcile_parser.add_argument(
        "youtube_video_id"
    )

    reconcile_parser.add_argument(
        "--confirm",
        action="store_true"
    )
    args = parser.parse_args()

    config = yaml.safe_load(

        Path(args.config).read_text(
            encoding="utf-8"
        )
    )

    settings = config.get("publishing", {})

    recovery = UploadRecoveryManager(

        database_path=settings.get(
            "database_path",
            "database/publishing_queue.db"
        ),

        max_attempts=settings.get(
            "max_upload_attempts",
            5
        ),

        initial_delay=settings.get(
            "retry_delay_seconds",
            60
        ),

        max_delay=settings.get(
            "max_retry_delay_seconds",
            1800
        )
    )

    if args.command == "stats":

        result = recovery.stats()

    elif args.command == "list":

        result = recovery.get_states(
            state=args.state
        )

    elif args.command == "show":

        result = recovery.get_state(
            args.queue_id
        )

        if result:

            result["has_session"] = bool(
                result.pop("session_uri", None)
            )

    elif args.command == "recover":

        if not args.execute:

            result = recovery.get_states(
                state="uploading"
            )

        else:

            if not args.confirm_worker_stopped:

                parser.error(
                    "Recovery requires "
                    "--confirm-worker-stopped."
                )

            with ApplicationLock(settings.get("worker_lock", "database/publishing_worker.lock")):
                result = recovery.recover_interrupted(confirmed_worker_stopped=True)
    elif args.command == "orphans":

        if not args.execute:

            result = recovery.get_orphaned_uploads()

        else:

            if not args.confirm_worker_stopped:

                parser.error(
                    "Confirm that the publishing worker has stopped."
                )

            with ApplicationLock(
                settings.get(
                    "worker_lock",
                    "database/publishing_worker.lock"
                )
            ):

                result = recovery.recover_orphaned_uploads(
                    confirmed_worker_stopped=True
                )

    elif args.command == "reconcile":

        with ApplicationLock(
            settings.get(
                "worker_lock",
                "database/publishing_worker.lock"
            )
        ):

            result = {
                "success": recovery.reconcile_confirmed_upload(

                    queue_id=args.queue_id,

                    youtube_video_id=args.youtube_video_id,

                    confirmed=args.confirm
                )
            }
    print(

        json.dumps(

            result,

            indent=4,

            ensure_ascii=False
        )
    )


if __name__ == "__main__":

    main()