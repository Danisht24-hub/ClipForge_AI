import json

from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml

from pipeline.metadata_verifier import (
    MetadataVerifier,
    VerificationError
)

from pipeline.processing_queue import ProcessingQueue
from pipeline.processing_worker import ProcessingWorker
from pipeline.processing_executor import write_result


def main():

    print("=" * 60)

    print("CLIPFORGE AI - PHASE 20 TESTS")

    print("=" * 60)

    passed = 0

    def success(name):

        nonlocal passed

        passed += 1

        print(f"PASS [{passed:02}] {name}")

    source = SimpleNamespace(

        id="test_source",

        enabled=True,

        reuse_authorized=True,

        platform="youtube",

        channel_id="UC_TEST_CHANNEL",

        min_duration_seconds=120,

        max_duration_seconds=14400
    )

    job = {

        "source_id": "test_source",

        "platform": "youtube",

        "video_id": "abcdefghijk",

        "reuse_authorized": True
    }

    metadata = {

        "id": "abcdefghijk",

        "channel_id": "UC_TEST_CHANNEL",

        "title": "Test Video",

        "duration": 600,

        "availability": "public",

        "is_live": False,

        "live_status": "not_live"
    }

    verifier = MetadataVerifier()

    def verify(data):

        with patch.object(

            verifier,

            "extract_metadata",

            return_value=data
        ):

            return verifier.verify(
                job,
                source
            )

    def expect_failure(data, retryable=False):

        try:

            verify(data)

        except VerificationError as error:

            assert error.retryable == retryable

        else:

            raise AssertionError(
                "Invalid video accepted."
            )

    result = verify(metadata)

    assert result.video_id == "abcdefghijk"

    assert result.duration_seconds == 600

    success("Valid metadata accepted")

    expect_failure({

        **metadata,

        "channel_id": "WRONG_CHANNEL"
    })

    success("Channel mismatch rejected")

    expect_failure({

        **metadata,

        "id": "wrongvideo"
    })

    success("Video identity mismatch rejected")

    expect_failure({

        **metadata,

        "duration": 30
    })

    success("Minimum duration enforced")

    expect_failure({

        **metadata,

        "duration": 20000
    })

    success("Maximum duration enforced")

    expect_failure({

        **metadata,

        "duration": None

    }, retryable=True)

    success("Missing duration classified as retryable")

    expect_failure({

        **metadata,

        "availability": "private"
    })

    success("Private video rejected")

    expect_failure({

        **metadata,

        "availability": None

    }, retryable=True)

    success("Unknown availability rejected")

    expect_failure({

        **metadata,

        "is_live": True

    }, retryable=True)

    success("Active livestream deferred")

    expect_failure({

        **metadata,

        "live_status": "was_live"
    })

    success("Livestream archive policy enforced")

    source.reuse_authorized = False

    expect_failure(metadata)

    source.reuse_authorized = True

    success("Authorization rechecked")

    with TemporaryDirectory() as directory:

        root = Path(directory)

        result_path = root / "result.json"

        write_result(

            result_path,

            {
                "success": True,
                "clips_generated": 3
            }
        )

        result = json.loads(

            result_path.read_text(
                encoding="utf-8"
            )
        )

        assert result["success"]

        assert result["clips_generated"] == 3

        success("Atomic executor result storage")

        queue = ProcessingQueue(
            root / "processing.db"
        )

        job_id = queue.add_job(

            source_id="test_source",

            video_id="abcdefghijk",

            video_url=(
                "https://www.youtube.com/watch?v="
                "abcdefghijk"
            ),

            reuse_authorized=True
        )

        config = {

            "processing": {

                "enabled": False,

                "auto_process": False,

                "database_path": str(
                    root / "processing.db"
                ),

                "workspace_directory": str(
                    root / "workspace"
                ),

                "log_directory": str(
                    root / "logs"
                )
            },

            "source_monitor": {

                "database_path": str(
                    root / "sources.db"
                ),

                "sources_file": str(
                    root / "sources.yaml"
                )
            }
        }

        config_path = root / "config.yaml"

        config_path.write_text(

            yaml.safe_dump(config),

            encoding="utf-8"
        )

        worker = ProcessingWorker(config_path)

        assert worker.run_once() is None

        assert queue.get_job(
            job_id
        )["status"] == "pending"

        success("Disabled processing cannot claim jobs")

        config["processing"]["enabled"] = True

        config_path.write_text(

            yaml.safe_dump(config),

            encoding="utf-8"
        )

        worker = ProcessingWorker(config_path)

        assert worker.run_once() is None

        success("Automatic execution safety switch")

        config["processing"]["auto_process"] = True

        config_path.write_text(

            yaml.safe_dump(config),

            encoding="utf-8"
        )

        worker = ProcessingWorker(config_path)

        with patch.object(

            worker,

            "execute_claimed_job",

            return_value="completed"

        ) as mock_executor:

            assert worker.run_once() == "completed"

            mock_executor.assert_called_once()

        claimed = queue.get_job(job_id)

        assert claimed["status"] == "running"

        assert claimed["attempts"] == 1

        success("Worker claims jobs for isolated execution")

        assert queue.heartbeat(

            job_id,

            claimed["worker_id"],

            claimed["claim_token"]
        )

        success("Worker heartbeat compatibility")

        status = worker.record_failure(

            claimed,

            "Simulated recoverable error"
        )

        assert status == "retry_wait"

        success("Worker retry integration")

    print("\n" + "=" * 60)

    print(f"ALL {passed} PHASE 20 TESTS PASSED")

    print("=" * 60)


if __name__ == "__main__":

    main()