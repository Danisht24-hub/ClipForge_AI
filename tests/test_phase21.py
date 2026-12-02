import json

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml

from pipeline.application_lock import ApplicationLock

from pipeline.orchestrator_state import OrchestratorState

from pipeline.orchestrator import ClipForgeOrchestrator


def main():

    print("=" * 60)

    print("CLIPFORGE AI - PHASE 21 TESTS")

    print("=" * 60)

    passed = 0

    def success(name):

        nonlocal passed

        passed += 1

        print(f"PASS [{passed:02}] {name}")

    with TemporaryDirectory() as directory:

        root = Path(directory)

        # Application locking

        lock_path = root / "application.lock"

        first = ApplicationLock(lock_path)

        second = ApplicationLock(lock_path)

        assert first.acquire()

        success("Application lock acquisition")

        assert not second.acquire()

        success("Duplicate application prevention")

        first.release()

        assert second.acquire()

        second.release()

        success("Application lock release")

        # Persistent state

        state_path = root / "state.json"

        state = OrchestratorState(state_path)

        state.start()

        assert state.snapshot()["status"] == "running"

        success("Application session initialization")

        state.update_service(

            "test_service",

            status="running",

            pid=1234
        )

        snapshot = OrchestratorState.read(
            state_path
        )

        assert snapshot["services"][
            "test_service"
        ]["pid"] == 1234

        success("Persistent service state")

        state.update_statistics({

            "processing": {

                "pending": 5
            }
        })

        assert state.snapshot()["statistics"][
            "processing"
        ]["pending"] == 5

        success("Persistent statistics")

        state.record_error(
            "Simulated application error"
        )

        assert state.snapshot()["last_error"] == (
            "Simulated application error"
        )

        success("Persistent error reporting")

        state.stop()

        assert state.snapshot()["status"] == "stopped"

        success("Application shutdown state")

        # Orchestrator setup

        config = {

            "orchestrator": {

                "enabled": False,

                "instance_lock": str(
                    root / "orchestrator.lock"
                ),

                "state_file": str(
                    root / "orchestrator_state.json"
                ),

                "log_directory": str(
                    root / "logs"
                ),

                "services": {

                    "source_monitor": False,

                    "processing_worker": False,

                    "processing_scheduler": True,

                    "publishing_handoff": True,

                    "publishing_worker": False
                }
            },

            "processing": {

                "enabled": False,

                "database_path": str(
                    root / "processing.db"
                )
            },

            "source_monitor": {

                "enabled": False,

                "database_path": str(
                    root / "sources.db"
                ),

                "sources_file": str(
                    root / "sources.yaml"
                )
            },

            "publishing": {

                "enabled": False,

                "database_path": str(
                    root / "publishing.db"
                )
            }
        }

        config_path = root / "config.yaml"

        def save_config():

            config_path.write_text(

                yaml.safe_dump(config),

                encoding="utf-8"
            )

        save_config()

        orchestrator = ClipForgeOrchestrator(
            config_path
        )

        assert not orchestrator.run_once()

        success("Disabled orchestrator safety switch")

        assert orchestrator.restart_delay(1) == 10

        assert orchestrator.restart_delay(2) == 20

        assert orchestrator.restart_delay(3) == 40

        assert orchestrator.restart_delay(20) == 300

        success("Service restart exponential backoff")

        assert not orchestrator.services[
            "source_monitor"
        ].enabled

        assert not orchestrator.services[
            "processing_worker"
        ].enabled

        success("Disabled service configuration")

        config["orchestrator"]["enabled"] = True

        save_config()

        orchestrator = ClipForgeOrchestrator(
            config_path
        )

        assert orchestrator.run_once()

        snapshot = OrchestratorState.read(

            config["orchestrator"]["state_file"]
        )

        assert snapshot["status"] == "stopped"

        assert snapshot["statistics"][
            "processing"
        ]["total_jobs"] == 0

        success("Single-cycle orchestration")

        # Periodic error isolation

        def broken_service():

            raise RuntimeError(
                "Simulated failure"
            )

        orchestrator.periodic_tasks[
            "broken_service"
        ] = {

            "function": broken_service,

            "interval": 30,

            "enabled": True,

            "next_run": 0
        }

        orchestrator.run_periodic_tasks()

        snapshot = orchestrator.state.snapshot()

        assert snapshot["services"][
            "broken_service"
        ]["status"] == "error"

        success("Periodic task failure isolation")

        # Publishing handoff

        handoff = orchestrator.handoff

        assert handoff.run_once().scanned == 0

        success("Disabled publishing safety switch")

        handoff.record(

            job_id=1,

            status="failed",

            error="Simulated handoff failure"
        )

        record = handoff.get_handoff(1)

        assert record["status"] == "failed"

        assert record["attempts"] == 1

        success("Persistent publishing handoff failure")

        handoff.record(

            job_id=1,

            status="completed",

            clips_added=3
        )

        record = handoff.get_handoff(1)

        assert record["status"] == "completed"

        assert record["attempts"] == 2

        assert record["clips_added"] == 3

        success("Publishing handoff recovery")

        # Mock service supervision

        service = orchestrator.services[
            "source_monitor"
        ]

        service.enabled = True

        with patch(
            "pipeline.orchestrator.subprocess.Popen"
        ) as mocked_process, patch("pipeline.orchestrator.attach_process"), patch("pipeline.orchestrator.close_process_job"):

            process = mocked_process.return_value

            process.pid = 5678

            process.poll.return_value = None

            assert orchestrator.start_service(
                service
            )

            mocked_process.assert_called_once()

            success("Managed subprocess startup")

            process.poll.return_value = 1

            orchestrator.supervise_services()

            assert service.process is None

            assert service.restart_count == 1

            assert service.failures == 1

            success("Failed service restart scheduling")

        orchestrator.request_stop()

        assert orchestrator.stop_event.is_set()

        success("Application stop signal")

    print("\n" + "=" * 60)

    print(f"ALL {passed} PHASE 21 TESTS PASSED")

    print("=" * 60)


if __name__ == "__main__":

    main()