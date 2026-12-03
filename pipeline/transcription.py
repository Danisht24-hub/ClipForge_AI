import json
import time
from pathlib import Path

from faster_whisper import WhisperModel


class Transcriber:

    def __init__(
        self,
        model_size="small",
        device="cpu",
        compute_type="int8",
        language="en"
    ):

        self.language = None if language == "auto" else language

        print(f"[INFO] Loading Whisper model: {model_size}")

        self.model = WhisperModel(
            model_size,
            device=device,
            compute_type=compute_type,
            download_root="models",
            local_files_only=True
        )

    def transcribe(self, audio_path):

        start_time = time.perf_counter()

        segments, info = self.model.transcribe(
            audio_path,
            language=self.language,
            beam_size=5,
            word_timestamps=True,
            vad_filter=True
        )

        result = {
            "language": info.language,
            "duration": info.duration,
            "segments": []
        }

        for segment in segments:

            words = []

            for word in segment.words or []:

                words.append({
                    "word": word.word.strip(),
                    "start": word.start,
                    "end": word.end,
                    "probability": word.probability
                })

            result["segments"].append({
                "start": segment.start,
                "end": segment.end,
                "text": segment.text.strip(),
                "words": words
            })

            print(
                f"[{segment.start:.2f}s - "
                f"{segment.end:.2f}s] "
                f"{segment.text}"
            )

        elapsed = time.perf_counter() - start_time

        result["processing_time"] = round(elapsed, 2)

        print(
            f"\n[SUCCESS] Transcription completed "
            f"in {elapsed:.2f} seconds"
        )

        return result

    @staticmethod
    def save_transcript(transcript, output_path):

        output_path = Path(output_path)

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        with open(
            output_path,
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                transcript,
                file,
                indent=4,
                ensure_ascii=False
            )

        print(f"[SUCCESS] Saved: {output_path}")