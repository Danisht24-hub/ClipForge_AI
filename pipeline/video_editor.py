import json
import shutil
import subprocess
import tempfile

from pathlib import Path

from pipeline.subtitles import SubtitleGenerator
from pipeline.vertical_layout import VerticalLayout
from pipeline.smart_reframe import estimate_reframe, crop_filter
from pipeline.process_containment import ffmpeg_timeout

_REAL_UNAVAILABLE_ENCODERS = set()


def reset_encoder_cache():
    _REAL_UNAVAILABLE_ENCODERS.clear()


class VideoEditor:

    def __init__(self, config):

        self.config = config

        self.video_config = config["video"]

        self.render_config = config.get(
            "rendering", {}
        )

        self.quality_config = config.get(
            "quality", {}
        )

        self.subtitle_generator = SubtitleGenerator(
            config["subtitles"]
        )

        self.layout = VerticalLayout(config)
        self._failed_encoders = set()

    # --------------------------------------
    # Encoder settings
    # --------------------------------------

    def encoder_arguments(self, encoder):

        if encoder == "h264_nvenc":

            return [
                "-c:v", "h264_nvenc",

                "-preset",
                str(
                    self.video_config.get(
                        "gpu_preset", "p4"
                    )
                ),

                "-cq",
                str(
                    self.video_config.get(
                        "gpu_cq", 21
                    )
                )
            ]

        return [
            "-c:v", "libx264",

            "-preset",
            self.video_config.get(
                "cpu_preset", "fast"
            ),

            "-crf",
            str(
                self.video_config.get(
                    "cpu_crf", 20
                )
            )
        ]

    # --------------------------------------
    # Build FFmpeg command
    # --------------------------------------

    def build_command(
        self,
        video_path,
        start,
        duration,
        subtitle_path,
        output_path,
        encoder,
        layout_filter=None
    ):

        layout_filter = layout_filter or self.layout.build_filter()

        full_filter = (
            layout_filter
            + ";[vertical]ass=filename="
            + subtitle_path
            + "[final]"
        )

        command = [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-y",

            "-ss", str(start),

            "-i", str(video_path),

            "-t", str(duration),

            "-filter_complex_threads", "2",

            "-filter_complex", full_filter,

            "-map", "[final]",

            "-map", "0:a:0?"
        ]

        wm = self.config.get('_inline_watermark')
        if wm:
            # Add the PNG as a second input and overlay on the completed frame.
            i = command.index('-t')
            command[i:i] = ['-i', wm['path']]
            width = max(16, int(self.video_config.get('width',1080)*.105)//2*2)
            margin = max(8, int(self.video_config.get('width',1080)*.035))
            opacity = float(wm['opacity'])
            graph = command.index('-filter_complex')+1
            command[graph] += f';[1:v]scale={width}:-2,format=rgba,colorchannelmixer=aa={opacity}[wm];[final][wm]overlay={margin}:{margin}:eof_action=repeat[branded]'
            command[command.index('-map')+1] = '[branded]'

        command.extend(
            self.encoder_arguments(encoder)
        )

        command.extend([
            "-c:a", "aac",

            "-b:a",
            self.render_config.get(
                "audio_bitrate", "192k"
            ),

            "-r",
            str(
                self.video_config.get("fps", 30)
            ),

            "-pix_fmt",
            self.render_config.get(
                "pixel_format", "yuv420p"
            ),

            "-movflags", "+faststart",

            str(output_path)
        ])

        return command

    # --------------------------------------
    # Render individual highlight
    # --------------------------------------

    @staticmethod
    def estimate_reframe(video_path, start, duration, width, height):
        return estimate_reframe(video_path, start, duration, width, height)

    def render_clip(
        self,
        video_path,
        transcript,
        highlight,
        output_directory
    ):

        video_path = Path(video_path).resolve()

        output_directory = Path(
            output_directory
        ).resolve()

        output_directory.mkdir(
            parents=True,
            exist_ok=True
        )

        rank = highlight["rank"]

        start = highlight["start"]

        end = highlight["end"]

        duration = end - start

        output_path = (
            output_directory
            / f"{video_path.stem}_short_{rank:02d}.mp4"
        )

        # Keep subtitle files inside each rendered job/clip directory.
        subtitle_path = output_directory / "subtitles" / f"{video_path.stem}_short_{rank:02d}.ass"
        layout_filter = None
        subtitle_generator = self.subtitle_generator
        selected_layout = self.config.get("layout", {}).get("mode", "blurred_background")
        if selected_layout == "smart_crop":
            width = self.video_config.get("width", 1080)
            height = self.video_config.get("height", 1920)
            try:
                plan = self.estimate_reframe(video_path, start, duration, width, height)
            except Exception as error:
                print("[SMART CROP] Detection unavailable:", type(error).__name__)
                plan = None
            if plan is not None:
                layout_filter = crop_filter(plan, width, height)
                settings = dict(self.config["subtitles"])
                if self.config.get("layout", {}).get("adaptive_caption_position", True):
                    # ASS uses the configured script resolution (1080x1920 by default).
                    settings["position_y"] = round(1920 * plan.caption_fraction)
                subtitle_generator = SubtitleGenerator(settings)
                selected_layout = "face_guided_crop"
            else:
                fallback_config = dict(self.config)
                fallback_config["layout"] = dict(self.config.get("layout", {}), mode="blurred_background")
                layout_filter = VerticalLayout(fallback_config).build_filter()
                selected_layout = "blurred_background_fallback"

        subtitle_generator.generate_ass(
            transcript,
            subtitle_path,
            start_time=start,
            end_time=end
        )

        encoder = self.video_config.get(
            "encoder", "h264_nvenc"
        )

        fallback = self.video_config.get(
            "fallback_encoder", "libx264"
        )

        print("\n" + "=" * 60)

        print(f"[INFO] Rendering highlight #{rank}")

        print(f"[INFO] Start: {start:.2f}s")

        print(f"[INFO] End: {end:.2f}s")

        print(f"[INFO] Duration: {duration:.2f}s")

        print(f"[INFO] Score: {highlight['score']:.4f}")

        # Temporary working directory avoids
        # Windows drive-letter escaping issues
        # in FFmpeg subtitle filters.

        with tempfile.TemporaryDirectory() as temp:

            temp_path = Path(temp)

            shutil.copy2(
                subtitle_path,
                temp_path / "captions.ass"
            )

            render_timeout = ffmpeg_timeout(
                duration_seconds=duration,
                factor=15.0,
                overhead=600,
                min_seconds=900,
                max_seconds=7200,
            )

            real_sub = getattr(subprocess.run, "__module__", "") == "subprocess"
            active_encoder = encoder
            if encoder != fallback and (
                encoder in self._failed_encoders
                or (real_sub and encoder in _REAL_UNAVAILABLE_ENCODERS)
            ):
                active_encoder = fallback
                print(f"[INFO] Skipping unavailable {encoder}; using cached fallback {fallback}")

            command = self.build_command(
                video_path,
                start,
                duration,
                "captions.ass",
                output_path,
                active_encoder,
                layout_filter=layout_filter
            )

            used_encoder = active_encoder

            try:

                subprocess.run(
                    command,
                    cwd=temp,
                    check=True,
                    timeout=render_timeout
                )

            except subprocess.CalledProcessError:

                if active_encoder == fallback:
                    raise

                self._failed_encoders.add(active_encoder)
                if real_sub:
                    _REAL_UNAVAILABLE_ENCODERS.add(active_encoder)

                print(
                    "[WARNING] Primary encoder failed."
                )

                print(
                    f"[INFO] Switching to {fallback} (cached for subsequent renders)"
                )

                command = self.build_command(
                    video_path,
                    start,
                    duration,
                    "captions.ass",
                    output_path,
                    fallback,
                    layout_filter=layout_filter
                )

                subprocess.run(
                    command,
                    cwd=temp,
                    check=True,
                    timeout=render_timeout
                )

                used_encoder = fallback

        if (
            not output_path.is_file()
            or output_path.stat().st_size == 0
        ):

            raise RuntimeError(
                "Rendering produced an empty output."
            )

        print(
            f"[SUCCESS] Video saved: {output_path}"
        )

        return {
            "rank": rank,
            "start": start,
            "end": end,
            "duration": duration,
            "score": highlight["score"],
            "encoder": used_encoder,
            "layout": selected_layout,
            "video": str(output_path),
            "subtitles": str(subtitle_path)
        }

    # --------------------------------------
    # Render all qualifying highlights
    # --------------------------------------

    def render_all(
        self,
        video_path,
        transcript,
        highlights,
        output_directory
    ):

        minimum_score = self.quality_config.get(
            "min_highlight_score", 0.50
        )

        minimum_duration = self.quality_config.get(
            "min_clip_duration", 20
        )

        maximum_duration = self.quality_config.get(
            "max_clip_duration", 60
        )

        results = []

        for highlight in highlights:

            if highlight["score"] < minimum_score:

                print(
                    f"[SKIP] Highlight "
                    f"#{highlight['rank']}: low score"
                )

                continue

            if not (
                minimum_duration
                <= highlight["duration"]
                <= maximum_duration
            ):

                print(
                    f"[SKIP] Highlight "
                    f"#{highlight['rank']}: duration"
                )

                continue

            try:

                result = self.render_clip(
                    video_path,
                    transcript,
                    highlight,
                    output_directory
                )

                results.append(result)

            except Exception as error:

                print(
                    f"[ERROR] Highlight "
                    f"#{highlight['rank']}: {error}"
                )

        return results

    # --------------------------------------
    # Save rendering report
    # --------------------------------------

    @staticmethod
    def save_report(results, output_path):

        output_path = Path(output_path)

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        output_path.write_text(
            json.dumps(
                results,
                indent=4,
                ensure_ascii=False
            ),
            encoding="utf-8"
        )

        print(
            f"[SUCCESS] Report saved: {output_path}"
        )