import argparse
import json
import logging

from pathlib import Path

import yaml

from pipeline.orchestrator import ClipForgeOrchestrator

from pipeline.orchestrator_state import OrchestratorState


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

        description="ClipForge AI Central Orchestrator"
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

        "--status",

        action="store_true"
    )

    args = parser.parse_args()

    if args.status:

        config = yaml.safe_load(

            Path(args.config).read_text(
                encoding="utf-8"
            )
        )

        settings = config.get(
            "orchestrator", {}
        )

        state = OrchestratorState.read(

            settings.get(

                "state_file",

                "database/orchestrator_state.json"
            )
        )

        if state is None:

            print(
                "No orchestrator session recorded."
            )

        else:

            print(

                json.dumps(

                    state,

                    indent=4,

                    ensure_ascii=False
                )
            )

        return 0

    orchestrator = ClipForgeOrchestrator(
        args.config
    )

    if args.run_once:

        orchestrator.run_once()

    elif args.continuous:

        orchestrator.run_continuous()

    return 0


if __name__ == "__main__":

    raise SystemExit(main())