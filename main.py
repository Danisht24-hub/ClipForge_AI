import argparse
import json
import time

from pathlib import Path

import yaml

from pipeline.audio_extraction import extract_audio
from pipeline.transcription import Transcriber
from pipeline.highlight_detection import HighlightDetector
from pipeline.highlight_detection_v2 import HighlightDetectorV2
from pipeline.highlight_detection_v3 import HighlightDetectorV3
from pipeline.video_editor import VideoEditor
from pipeline.metadata_generator import MetadataGenerator
from pipeline.publishing_queue import PublishingQueue


class ClipForgeAI:

    def __init__(self, config_path="config.yaml"):

        p = Path(config_path).resolve()
        with p.open(
            encoding="utf-8"
        ) as file:

            raw_config = yaml.safe_load(file)

        from pipeline.channel_lifecycle import resolve_config_paths
        root_dir = p.parents[3] if (p.parent.parent.name == "profiles" and p.parent.parent.parent.name == "data") else p.parent
        self.config = resolve_config_paths(root_dir, raw_config)

        self.pipeline_config = self.config.get(
            "pipeline", {}
        )

        self.paths = self.pipeline_config.get(
            "paths", {}
        )

        self.version = self.pipeline_config.get(
            "version", "0.2.0"
        )

    # ======================================
    # Utilities
    # ======================================

    @staticmethod
    def load_json(path):

        with open(
            path,
            encoding="utf-8"
        ) as file:

            return json.load(file)

    @staticmethod
    def save_json(data, path):

        path = Path(path)

        path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        path.write_text(
            json.dumps(
                data,
                indent=4,
                ensure_ascii=False
            ),
            encoding="utf-8"
        )

    @staticmethod
    def print_stage(number, name):

        print("\n" + "=" * 65)

        print(f"STAGE {number} — {name}")

        print("=" * 65)

    # ======================================
    # Stage 1: Audio extraction
    # ======================================

    def prepare_audio(
        self,
        video_path,
        audio_path,
        force=False
    ):

        reuse = self.pipeline_config.get(
            "reuse_audio", True
        )

        if (
            audio_path.is_file()
            and audio_path.stat().st_size > 44
            and reuse
            and not force
        ):

            print(
                "[CACHE] Using existing audio:"
            )

            print(audio_path)

            return audio_path

        audio_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        extract_audio(
            video_path,
            audio_path
        )

        return audio_path

    # ======================================
    # Stage 2: Transcription
    # ======================================

    def prepare_transcript(
        self,
        audio_path,
        transcript_path,
        force=False
    ):

        reuse = self.pipeline_config.get(
            "reuse_transcript", True
        )

        if (
            transcript_path.is_file()
            and reuse
            and not force
        ):

            try:

                transcript = self.load_json(
                    transcript_path
                )

                if (
                    "segments" in transcript
                    and "duration" in transcript
                ):

                    print(
                        "[CACHE] Using existing transcript"
                    )

                    return transcript

            except (
                json.JSONDecodeError,
                OSError
            ):

                print(
                    "[WARNING] Invalid cached transcript"
                )

        settings = self.config["transcription"]
        cache = getattr(self, "_transcriber_cache", None)
        if cache is None:
            cache = {}
            self._transcriber_cache = cache
        cache_key = (
            settings["model"],
            settings["device"],
            settings["compute_type"],
            settings.get("language", "en"),
        )
        transcriber = cache.get(cache_key)
        if transcriber is None:
            transcriber = Transcriber(
                model_size=settings["model"],
                device=settings["device"],
                compute_type=settings["compute_type"],
                language=settings.get("language", "en")
            )
            cache[cache_key] = transcriber

        transcript = transcriber.transcribe(
            audio_path
        )

        transcript_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        transcriber.save_transcript(

            transcript,

            transcript_path
        )

        return transcript

    # ======================================
    # Stage 3: Highlight detection
    # ======================================

    def prepare_highlights(
        self,
        transcript,
        audio_path,
        highlights_path,
        detector_version,
        max_clips,
        force=False,
        video_path=None
    ):

        reuse = self.pipeline_config.get(
            "reuse_highlights", True
        )

        if (
            highlights_path.is_file()
            and reuse
            and not force
        ):

            try:

                highlights = self.load_json(
                    highlights_path
                )

                if isinstance(highlights, list):

                    print(
                        "[CACHE] Using existing highlights"
                    )

                    return highlights[:max_clips]

            except (
                json.JSONDecodeError,
                OSError
            ):

                print(
                    "[WARNING] Invalid cached highlights"
                )

        from pipeline.music_library import resolve_sound_profile
        sp = resolve_sound_profile(self.config)

        if detector_version == "v1":

            detector_config = self.config[
                "highlights"
            ].copy()

            detector_config["max_clips"] = (
                max_clips
            )
            if sp:
                detector_config["sound_profile"] = sp

            detector = HighlightDetector(
                detector_config
            )

        elif detector_version == "v2":

            detector_config = self.config[
                "highlights_v2"
            ].copy()

            detector_config["max_clips"] = (
                max_clips
            )
            if sp:
                detector_config["sound_profile"] = sp

            detector = HighlightDetectorV2(
                detector_config
            )

        elif detector_version == "v3":

            detector_config = dict(self.config["highlights_v2"])
            detector_config.update(self.config.get("highlights_v3", {}))
            detector_config["max_clips"] = max_clips
            if sp:
                detector_config["sound_profile"] = sp
            detector = HighlightDetectorV3(detector_config, self.config.get("visual_analysis", {}))

        else:

            raise ValueError(
                f"Unknown detector: {detector_version}"
            )

        if detector_version == "v3":
            highlights = detector.detect(transcript, audio_path, video_path=video_path)
        else:
            highlights = detector.detect(transcript, audio_path)

        detector.save(

            highlights,

            highlights_path
        )

        return highlights

    # ======================================
    # Complete pipeline
    # ======================================

    def run(
    self,
    video_path,
    detector_version=None,
    max_clips=5,
    force=False,
    category="general",
    source_credit=None,
    source_url=None
    ):

        from pipeline.privacy_consent import require
        require(self.config)
        from pipeline.local_source_policy import local_only, require_remote, verify_input
        if local_only(self.config) or self.config.get('_local_source_receipt') is not None:
            if source_url: raise ValueError('A local source receipt cannot authorize remote input.')
            verify_input(video_path,self.config.get('_local_source_receipt'))
        # Optional category templates for existing automated jobs; absent by default.
        if not self.config.get("creator_job"):
            preset=self.config.get("creator_templates", {}).get(category)
            if preset:
                import copy
                from pipeline.creator_settings import normalize, apply_settings
                settings = normalize(dict(preset, category=category, max_clips=max_clips))
                clone = copy.copy(self)
                clone.config = copy.deepcopy(self.config)
                clone.pipeline_config = clone.config.get("pipeline", {})
                clone.pipeline_config["reuse_highlights"] = False
                apply_settings(clone.config, settings)
                return clone.run(video_path, "v3", max_clips, force, category, source_credit, source_url)
        def check_cancel(config):
            if config.get("_creator_cancel_marker"):
                from pipeline.creator_edit import check_cancel as creator_check
                creator_check(config)
        check_cancel(self.config)
        total_start = time.perf_counter()

        video_path = Path(video_path).resolve()

        if not video_path.is_file():

            raise FileNotFoundError(
                video_path
            )

        if detector_version is None:

            detector_version = (
                self.pipeline_config.get(
                    "highlight_detector",
                    "v1"
                )
            )

        video_name = video_path.stem

        audio_path = Path(

            self.paths.get(
                "audio", "data/audio"
            )

        ) / f"{video_name}.wav"

        transcript_path = Path(

            self.paths.get(
                "transcripts",
                "data/transcripts"
            )

        ) / f"{video_name}.json"

        highlights_path = Path(

            self.paths.get(
                "highlights",
                "data/highlights"
            )

        ) / (
            f"{video_name}_"
            f"{detector_version}_"
            f"{max_clips}.json"
        )

        output_directory = Path(

            self.paths.get(
                "clips", "output/clips"
            )

        ) / video_name / detector_version

        metadata_path = Path(

            self.paths.get(
                "metadata",
                "output/metadata"
            )

        ) / (
            f"{video_name}_"
            f"{detector_version}_report.json"
        )

        timings = {}

        print("=" * 65)

        print(
            f"CLIPFORGE AI — v{self.version}"
        )

        print("=" * 65)

        print(f"Input: {video_path.name}")

        print(f"Detector: {detector_version}")

        print(f"Maximum clips: {max_clips}")

        # -----------------------------
        # Stage 1
        # -----------------------------

        check_cancel(self.config)
        self.print_stage(
            1, "AUDIO EXTRACTION"
        )

        stage_start = time.perf_counter()

        audio_path = self.prepare_audio(

            video_path,

            audio_path,

            force
        )

        timings["audio_extraction"] = round(
            time.perf_counter() - stage_start,
            2
        )

        # -----------------------------
        # Stage 2
        # -----------------------------

        check_cancel(self.config)
        self.print_stage(
            2, "AI TRANSCRIPTION"
        )

        stage_start = time.perf_counter()

        transcript = self.prepare_transcript(

            audio_path,

            transcript_path,

            force
        )

        if self.config.get('_automatic_checkpoint_workspace'):
            from pipeline.processing_checkpoint import record_transcript
            try: record_transcript(self.config['_automatic_checkpoint_workspace'],transcript_path,self.config['transcription'])
            except (OSError,ValueError,KeyError): print('[CHECKPOINT] Transcript checkpoint unavailable; current job continues',flush=True)

        timings["transcription"] = round(
            time.perf_counter() - stage_start,
            2
        )

        # -----------------------------
        # Stage 3
        # -----------------------------

        check_cancel(self.config)
        self.print_stage(
            3, "HIGHLIGHT DETECTION"
        )

        stage_start = time.perf_counter()

        manual = self.config.get("_creator_manual")
        if manual and self.config.get("creator_job"):
            from pipeline.creator_edit import manual_highlight
            highlights = [manual_highlight(transcript, manual)]
            self.save_json(transcript, transcript_path)
            self.save_json(highlights, highlights_path)
            print("[CREATOR] Manual range; automatic scoring skipped")
        else:
            highlights = self.prepare_highlights(
                transcript, audio_path, highlights_path, detector_version,
                max_clips, force, video_path=video_path
            )

        if self.config.get("_automation_clip_range"):
            from pipeline.automation_policy import valid_highlight
            lo,hi=self.config["_automation_clip_range"]
            highlights=[h for h in highlights if valid_highlight(h,lo,hi)]
            if self.config.get('editing_v12',{}).get('enabled') is True:
                from pipeline.intelligent_editing import adjust_highlights
                highlights=adjust_highlights(highlights,transcript,lo,hi)

        timings["highlight_detection"] = round(
            time.perf_counter() - stage_start,
            2
        )

        print(
            f"[INFO] Selected "
            f"{len(highlights)} highlights"
        )

        # -----------------------------
        # Stage 4
        # -----------------------------

        check_cancel(self.config)
        self.print_stage(
            4, "AUTOMATIC VIDEO EDITING"
        )

        stage_start = time.perf_counter()

        editor_class = VideoEditor
        if self.config.get("creator_job"):
            from pipeline.creative_editor import CreativeVideoEditor
            editor_class = CreativeVideoEditor
        editor = editor_class(self.config)

        if self.config.get('_automation_clip_range') and self.config.get('editing_v12',{}).get('enabled') is True:
            from pipeline.intelligent_editing import render
            results=[]
            for h in highlights:
                if h['score'] < self.config.get('quality',{}).get('min_highlight_score',.5): continue
                check_cancel(self.config)
                try:
                    results.append(render(self.config,video_path,transcript,h,output_directory))
                except Cancelled:
                    raise
                except Exception as exc:
                    print("[AUTOMATION] Clip render skipped:", type(exc).__name__)
        else:
            results = editor.render_all(
    
                video_path,
    
                transcript,
    
                highlights,
    
                output_directory
            )
            if self.config.get("creator_job"):
                from pipeline.intelligent_editing import record_render_evidence
                for clip in results:
                    try:
                        record_render_evidence(self.config, clip, source_url=source_url)
                    except Exception as exc:
                        print("[CREATOR] Editing evidence validation failed:", type(exc).__name__)

        if self.config.get("_automation_clip_range"):
            from pipeline.automation_policy import verify_media
            valid=[]
            for clip in results:
                try:
                    verify_media(clip["video"],minimum=self.config["_automation_clip_range"][0],maximum=self.config["_automation_clip_range"][1]+10,vertical=True)
                    valid.append(clip)
                except Exception as exc:
                    print("[AUTOMATION] Rendered clip excluded by quality gate:",type(exc).__name__)
            results=valid
        timings["rendering"] = round(
            time.perf_counter() - stage_start,
            2
        )
                # ======================================
        # Stage 5: Metadata generation
        # ======================================

        check_cancel(self.config)
        self.print_stage(
            5, "AUTOMATIC METADATA GENERATION"
        )

        stage_start = time.perf_counter()

        publishing_metadata = []

        publish_metadata_path = metadata_path.with_name(
            f"{video_name}_{detector_version}_publish.json"
        )

        metadata_config = self.config.get("metadata", {})

        if metadata_config.get("enabled", True):

            generator = MetadataGenerator(
                metadata_config
            )

            publishing_metadata = generator.generate_all(
                results,
                highlights,
                category=category,
                source_credit=source_credit
            )

            rendered_by_rank = {clip["rank"]: clip for clip in results}
            for item in publishing_metadata:
                item["source_url"] = source_url
                if local_only(self.config) or self.config.get('_local_source_receipt') is not None:
                    item['_local_source_receipt']=self.config['_local_source_receipt']
                policy=self.config.get("automation_policy",{})
                tags=[t for t in policy.get("hashtags","").split() if t.startswith("#") and len(t)<=60]
                if self.config.get("_automation_clip_range"):
                    item["hashtags"]=list(dict.fromkeys([*item.get("hashtags",[]),*tags]))[:30]
                    if policy.get("description"):
                        item["description"]=(item.get("description","")+"\n\n"+policy["description"])[:5000]
                rendered = rendered_by_rank.get(item.get("rank"), {})
                evidence=rendered.get('editing_evidence')
                if evidence:
                    if evidence.get('decision',{}).get('source')!='creator_studio':
                        from pipeline.intelligent_editing import contextual_title
                        kind=evidence['decision']['classification']['category']
                        source_title=self.config.get('_source_context',{}).get('title')
                        item['category']='irl' if kind=='sports' else kind
                        item['title']=contextual_title(source_title,item.get('transcript'),kind,source_credit,metadata_config.get('max_title_length',90))
                        search_tags=generator.extract_search_keywords(source_title or item['title'],item.get('transcript',''),item['category'],source_credit)
                        topic_tags=generator.extract_topic_hashtags(search_tags,category=item['category'],limit=5)
                        item['search_tags']=search_tags
                        item['hashtags']=list(dict.fromkeys(['#Shorts',*tags,*topic_tags,*generator.generate_hashtags(item['category'])]))[:5]
                        item['description']=generator.generate_description(item.get('transcript',''),item['start'],item['end'],item['hashtags'],source_credit,source_title=source_title,search_keywords=search_tags)
                        if source_url: item['description']+='\n\nOriginal video: '+source_url
                        if policy.get('description'): item['description']+='\n\n'+policy['description']
                        item['description']=item['description'][:5000]
                    item['editing_evidence']=evidence
                if "rendered_duration" in rendered:
                    item["source_duration"] = item["duration"]
                    item["duration"] = rendered["rendered_duration"]

            generator.save(
                publishing_metadata,
                publish_metadata_path
            )

            try:
                from pipeline.instagram_export import export_ig_ready
                export_ig_ready(self.config, publishing_metadata)
            except Exception:
                pass

            print(
                f"[SUCCESS] Metadata generated for "
                f"{len(publishing_metadata)} clips"
            )

        else:

            print("[SKIP] Metadata generation disabled")

        timings["metadata_generation"] = round(
            time.perf_counter() - stage_start,
            2
        )
                # ======================================
        # Stage 6: Publishing queue
        # ======================================

        check_cancel(self.config)
        self.print_stage(
            6, "PUBLISHING QUEUE"
        )

        stage_start = time.perf_counter()

        publishing_config = self.config.get(
            "publishing", {}
        )

        queue_result = {
            "added": 0,
            "duplicates": 0,
            "failed": 0
        }

        if (
            publishing_config.get("enabled", False)
            and publishing_metadata
        ):

            queue = PublishingQueue(
                database_path=publishing_config.get(
                    "database_path",
                    "database/publishing_queue.db"
                )
            )

            queue_result = queue.add_all(

                publishing_metadata,

                channel_id=publishing_config.get(
                    "channel_id", "default"
                ),

                auto_approve=not local_only(self.config) and publishing_config.get(
                    "auto_approve", False
                )
            )

            if self.config.get("duplicates", {}).get("enabled", False) is True:
                from pipeline.duplicate_intelligence import index_registered_metadata
                index_registered_metadata(queue, publishing_metadata, publishing_config.get("channel_id", "default"))

            print(
                f"[QUEUE] Newly registered: "
                f"{queue_result['added']}"
            )

            print(
                f"[QUEUE] Duplicates skipped: "
                f"{queue_result['duplicates']}"
            )

            print(
                f"[QUEUE] Failed registrations: "
                f"{queue_result['failed']}"
            )

            statistics = queue.get_statistics()

            print(
                f"[QUEUE] Total database clips: "
                f"{statistics['total']}"
            )

        else:

            print(
                "[SKIP] Publishing queue disabled "
                "or no metadata available"
            )

        timings["publishing_queue"] = round(
            time.perf_counter() - stage_start,
            2
        )

        # -----------------------------
        # Stage 7
        # -----------------------------

        check_cancel(self.config)
        self.print_stage(
            7, "GENERATION REPORT"
        )

        total_elapsed = round(
            time.perf_counter() - total_start,
            2
        )

        if results:
            status = "completed"
        else:
            status = "no_clips_generated"

        report = {

            "application": "ClipForge AI",

            "version": self.version,

            "status": status,

            "input_video": str(video_path),

            "source_duration": transcript[
                "duration"
            ],

            "detector": detector_version,

            "highlights_selected": len(highlights),
            "selection_mode": "manual" if manual else "automatic",
            "highlights_not_rendered": max(0,len(highlights)-len(results)),

            "clips_generated": len(results),

            "processing_time": total_elapsed,

            "stage_timings": timings,

            "clips": results,

            "category": category,

            "source_credit": source_credit,

            "source_url": source_url,

            "metadata_generated": len(publishing_metadata),

            "publishing_metadata_path": (
                str(publish_metadata_path)
                if publishing_metadata else None
            ),
            "publishing_queue": queue_result,
        }

        self.save_json(
            report,
            metadata_path
        )

        print("\n" + "=" * 65)

        print(
            "CLIPFORGE AI — PIPELINE FINISHED"
        )

        print("=" * 65)

        print(f"Status: {status}")

        print(
            f"Clips generated: {len(results)}"
        )

        print(
            f"Total processing time: "
            f"{total_elapsed:.2f}s"
        )

        print("\nStage timings:")

        for stage, elapsed in timings.items():

            print(
                f"  {stage}: {elapsed:.2f}s"
            )

        print(
            f"\nOutput directory:\n"
            f"{output_directory}"
        )

        print(
            f"\nGeneration report:\n"
            f"{metadata_path}"
        )

        return report


# ==========================================
# Command-line interface
# ==========================================

def main():

    parser = argparse.ArgumentParser(
        description="ClipForge AI — Automatic Shorts Generator"
    )

    # Input source

    source = parser.add_mutually_exclusive_group(
        required=True
    )

    source.add_argument(
        "--input",
        help="Path to a local video file"
    )

    source.add_argument(
        "--url",
        help="Authorized downloadable video URL"
    )

    # Highlight detection

    parser.add_argument(
        "--detector",
        choices=["v1", "v2", "v3"],
        default=None
    )

    parser.add_argument(
        "--max-clips",
        type=int,
        default=5
    )

    # Content category

    parser.add_argument(
        "--category",
        choices=[
            "general",
            "gaming",
            "podcast",
            "educational",
            "interview",
            "comedy",
            "motivation",
            "irl"
        ],
        default="general"
    )

    # Source attribution

    parser.add_argument(
        "--source-credit",
        default=None
    )

    # Cache settings

    parser.add_argument(
        "--force",
        action="store_true"
    )

    parser.add_argument("--config", default="config.yaml")
    args = parser.parse_args()

    if args.max_clips < 1:
        parser.error("--max-clips must be positive")

    app = ClipForgeAI(args.config)
    from pipeline.privacy_consent import require
    from pipeline.local_source_policy import local_only, MESSAGE
    require(app.config)
    if local_only(app.config): parser.error(MESSAGE + " Use Creator Studio for isolated import and rights confirmation.")

    video_path = args.input
    source_credit = args.source_credit
    source_url = None

    # ======================================
    # URL ingestion
    # ======================================

    if args.url:

        from pipeline.video_ingestion import VideoIngestion

        print("\n" + "=" * 65)
        print("STAGE 0 — VIDEO INGESTION")
        print("=" * 65)

        ingestion = VideoIngestion(
            app.config["ingestion"]
        )

        video_path, source_info = ingestion.download(
            args.url
        )

        source_url = source_info.get(
            "source_url", args.url
        )

        if not source_credit:

            source_credit = (
                source_info.get("uploader")
                or source_info.get("channel")
            )

        print(
            f"[INFO] Source title: "
            f"{source_info.get('title')}"
        )

        print(
            f"[INFO] Source creator: {source_credit}"
        )

    # ======================================
    # Complete pipeline
    # ======================================

    report = app.run(
        video_path=video_path,
        detector_version=args.detector,
        max_clips=args.max_clips,
        force=args.force,
        category=args.category,
        source_credit=source_credit,
        source_url=source_url
    )

    if report["clips_generated"] == 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()