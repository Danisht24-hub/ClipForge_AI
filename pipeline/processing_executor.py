import argparse
import json
import traceback

from pathlib import Path

import yaml

from pipeline.metadata_verifier import (
    MetadataVerifier,
    VerificationError
)

from pipeline.source_config import SourceConfigManager
from pipeline.source_registry import SourceRegistry
from pipeline.processing_queue import ProcessingQueue


def write_result(path, result):

    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    temporary_path = path.with_suffix(".tmp")

    temporary_path.write_text(

        json.dumps(
            result,
            indent=4,
            ensure_ascii=False
        ),

        encoding="utf-8"
    )

    temporary_path.replace(path)


def execute_job(
    config_path,
    job_id,
    worker_id,
    claim_token,
    workspace
):

    from main import ClipForgeAI

    from pipeline.video_ingestion import (
        VideoIngestion
    )

    workspace = Path(workspace).resolve()

    workspace.mkdir(
        parents=True,
        exist_ok=True
    )

    p = Path(config_path).resolve()
    with p.open(
        encoding="utf-8"
    ) as file:

        raw_config = yaml.safe_load(file)

    from pipeline.channel_lifecycle import resolve_config_paths
    root_dir = p.parents[3] if (p.parent.parent.name == "profiles" and p.parent.parent.parent.name == "data") else p.parent
    config = resolve_config_paths(root_dir, raw_config)

    from pipeline.local_source_policy import require_remote
    require_remote(config)
    processing = config.get("processing", {})

    source_settings = config.get(
        "source_monitor", {}
    )

    if not processing.get("enabled", False):

        raise VerificationError(
            "Automatic processing is disabled."
        )

    if not processing.get("auto_process", False):

        raise VerificationError(
            "Automatic execution is disabled."
        )

    queue = ProcessingQueue(

        processing.get(
            "database_path",
            "database/processing_queue.db"
        )
    )

    def verify_ownership():

        current = queue.get_job(job_id)

        if (
            current is None
            or current["status"] != "running"
            or current["worker_id"] != worker_id
            or current["claim_token"] != claim_token
        ):

            raise VerificationError(
                "Job ownership lost."
            )

        return current

    job = verify_ownership()

    def load_current_source():

        manager = SourceConfigManager(

            source_settings.get(
                "sources_file",
                "sources.yaml"
            )
        )

        sources = manager.load()

        source = next(
            (
                item for item in sources

                if item.id == job["source_id"]
            ),

            None
        )

        if source is None:

            raise VerificationError(
                "Source configuration not found."
            )

        return source

    source = load_current_source()

    registry = SourceRegistry(

        source_settings.get(
            "database_path",
            "database/source_registry.db"
        )
    )

    registered_source = registry.get_source(
        source.id
    )

    if (
        registered_source is None
        or registered_source["channel_id"]
        != source.channel_id
    ):

        raise VerificationError(
            "Registered channel identity mismatch."
        )

    registered_video = registry.get_video(
        job["video_id"],
        job["platform"]
    )

    if (
        registered_video is None
        or registered_video["source_id"] != source.id
        or registered_video["status"] == "baseline"
    ):

        raise VerificationError(
            "Video is not eligible for execution."
        )

    verifier = MetadataVerifier(

        timeout_seconds=processing.get(
            "metadata_timeout_seconds",
            60
        ),

        discover_livestreams=source_settings.get(
            "discover_livestreams",
            False
        )
    )

    print("[STAGE 0] Verifying video metadata")

    metadata = verifier.verify(
        job,
        source
    )

    # Recheck permissions immediately before downloading.

    source = load_current_source()

    if (
        not source.enabled
        or not source.reuse_authorized
        or source.channel_id != metadata.channel_id
    ):

        raise VerificationError(
            "Source permissions changed."
        )

    verify_ownership()

    from pipeline.lifecycle import admission, settings as lifecycle_settings
    from pipeline.storage_planning import StorageDeferred, require_downstream
    from pipeline.merge_recovery import recover_job
    from pipeline.processing_checkpoint import atomic
    atomic(workspace/'verified_duration.json', {'video_id':metadata.video_id,'duration':metadata.duration_seconds})

    ingestion_config = dict(
        config.get("ingestion", {})
    )

    ingestion_config["download_directory"] = str(
        workspace / "raw"
    )

    ingestion_config['_managed_download'] = dict(config=config, metadata=metadata,
        workspace=workspace, max_clips=job['max_clips'])
    ingestion = VideoIngestion(
        ingestion_config
    )

    print("[STAGE 1] Downloading video")

    from pipeline.processing_checkpoint import restore_source,record_source,restore_transcript
    video_path, prior, checkpoint = restore_source(workspace,metadata)
    from pipeline.shared_source_library import donors, restore_shared_source, restore_shared_transcript
    shared_attempts = donors(config_path, workspace, metadata)
    if video_path is None:
        video_path, prior, checkpoint = restore_shared_source(workspace, metadata, config, job["max_clips"], shared_attempts)
    if video_path is None:
        recovery = recover_job(workspace.parent, metadata.video_id, metadata,
                               cleanup=lifecycle_settings(config)['cleanup'],config=config)
        video_path, prior, checkpoint = restore_source(workspace,metadata)
        if video_path is None and recovery == 'waiting':
            raise StorageDeferred('Verified split download retained; waiting for safe merge capacity or conflicting final-file review')
    allowed, reason = admission(config)
    if not allowed: raise StorageDeferred(reason)
    if video_path is None:
        video_path, source_info = ingestion.download(metadata.video_url)
        if source_info.get('id')!=job['video_id']:
            raise VerificationError('Downloaded video identity mismatch.')
        try: checkpoint=record_source(workspace,video_path,metadata)
        except (OSError,ValueError):
            checkpoint=None
            print("[CHECKPOINT] Source checkpoint unavailable; current job continues",flush=True)

    require_downstream(config, metadata.duration_seconds, job['max_clips'])
    verify_ownership()

    source = load_current_source()

    if (
        not source.enabled
        or not source.reuse_authorized
    ):

        raise VerificationError(
            "Content authorization withdrawn."
        )

    app = ClipForgeAI(
        config_path=config_path
    )

    # Keep the existing publishing queue disabled
    # during isolated processing.
    #
    # Publishing handoff will be performed only
    # after successful job completion.

    app.config.setdefault(
        "publishing", {}
    )

    app.config["publishing"]["enabled"] = False

    app.config["publishing"]["auto_approve"] = False

    app.config["publishing"]["auto_upload"] = False

    # Each attempt has a separate workspace to
    # prevent an abandoned attempt overwriting
    # another attempt's files.

    app.paths = {

        "audio": str(workspace / "audio"),

        "transcripts": str(
            workspace / "transcripts"
        ),

        "highlights": str(
            workspace / "highlights"
        ),

        "clips": str(workspace / "clips"),

        "metadata": str(
            workspace / "metadata"
        )
    }

    selected_detector = job["detector"]
    source_template = config.get("creator_source_templates", {}).get(source.id)
    if source_template:
        from pipeline.creator_settings import normalize, apply_settings
        settings = normalize(dict(source_template, category=job["category"], max_clips=job["max_clips"]))
        apply_settings(app.config, settings)
        selected_detector = "v3"

    # Enforce the policy after any category or source-specific template.
    from pipeline.automation_policy import enforce
    if not app.config.get("creator_job"):
        preset=config.get("creator_templates",{}).get(job["category"])
        if preset:
            from pipeline.creator_settings import normalize, apply_settings
            apply_settings(app.config, normalize(dict(preset,category=job["category"],max_clips=job["max_clips"])))
            selected_detector="v3"
    enforce(app.config, source.id)
    app.version="1.4.2-alpha"
    app.config["_automatic_checkpoint_workspace"]=str(workspace)
    if checkpoint and app.pipeline_config.get("reuse_transcript",True):
        if not restore_transcript(workspace,checkpoint,app.config["transcription"],video_path.stem):
            restore_shared_transcript(workspace, metadata, checkpoint, app.config["transcription"], video_path.stem, donors(config_path, workspace, metadata))
    if app.config.get('editing_v12',{}).get('enabled') is True:
        app.config['_source_context'] = dict(title=metadata.title, url=metadata.video_url, category=job['category'], source_id=source.id, verified_category=source.category)
        app.config.setdefault('visual_analysis',{})['_creator_cache']=str(workspace/'visual_cache'/'features.json')
        if source.category in ('podcast','interview'):
            app.config['visual_analysis']['sparse_seek']=True
        selected_detector='v3' 
    print("[STAGE 2] Executing ClipForge pipeline")

    report = app.run(

        video_path=video_path,

        detector_version=selected_detector,

        max_clips=job["max_clips"],

        category=job["category"],

        source_credit=job.get(
            "source_credit"
        ) or source.name,

        source_url=metadata.video_url,

        force=False
    )

    verify_ownership()

    return {

        "success": True,

        "job_id": job_id,

        "metadata_verified": True,

        "source_metadata": metadata.to_dict(),

        "workspace": str(workspace),

        "report": report
    }


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--config",
        required=True
    )

    parser.add_argument(
        "--job-id",
        required=True,
        type=int
    )

    parser.add_argument(
        "--worker-id",
        required=True
    )

    parser.add_argument(
        "--claim-token",
        required=True
    )

    parser.add_argument(
        "--workspace",
        required=True
    )

    parser.add_argument(
        "--result",
        required=True
    )

    args = parser.parse_args()

    try:

        result = execute_job(

            config_path=args.config,

            job_id=args.job_id,

            worker_id=args.worker_id,

            claim_token=args.claim_token,

            workspace=args.workspace
        )

        write_result(
            args.result,
            result
        )

        return 0

    except VerificationError as error:

        write_result(

            args.result,

            {
                "success": False,
                "error": str(error),
                "retryable": error.retryable
            }
        )

        return 1

    except Exception as error:

        from pipeline.storage_planning import StorageDeferred
        if isinstance(error, StorageDeferred):
            write_result(args.result, {"success":False,"error":"Storage protection: "+str(error),"storage_deferred":True})
            return 1
        from pipeline.source_errors import authentication_required
        auth_required=authentication_required(error)
        if not auth_required: traceback.print_exc()

        write_result(

            args.result,

            {
                "success": False,
                "error": "Source authentication required; resolve with authorized access before manually retrying." if auth_required else str(error),
                "retryable": not auth_required
            }
        )

        return 1


if __name__ == "__main__":

    raise SystemExit(main())