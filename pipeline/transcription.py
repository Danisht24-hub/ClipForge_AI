import json
import time
from pathlib import Path

import soundfile as sf

from faster_whisper import WhisperModel


class Transcriber:

    CHUNK_SECONDS = 300
    SAMPLE_RATE = 16000

    def __init__(
        self,
        model_size="small",
        device="cpu",
        compute_type="int8",
        language="en"
    ):

        self.language = None if language == "auto" else language

        print(f"[INFO] Loading Whisper model: {model_size}")

        from pipeline.release_guard import restricted, model_cache
        # Prefer an existing workspace-local model cache; otherwise use the
        # setup-managed per-account cache. Legacy installations are unchanged.
        cache = str(model_cache()) if restricted() and not Path('models').is_dir() else 'models'
        self.model = WhisperModel(
            model_size,
            device=device,
            compute_type=compute_type,
            download_root=cache,
            local_files_only=True
        )

    def _model_transcribe(self, audio, language):
        return self.model.transcribe(
            audio, language=language, beam_size=5,
            word_timestamps=True, vad_filter=True
        )

    def _audio_chunks(self, audio_path):
        """Bound Whisper's feature extraction for the pipeline's 16 kHz WAV."""
        with sf.SoundFile(str(audio_path)) as stream:
            if stream.samplerate != self.SAMPLE_RATE:
                raise ValueError("Chunked transcription requires 16 kHz audio")
            block_size = self.SAMPLE_RATE * self.CHUNK_SECONDS
            offset = 0
            while True:
                block = stream.read(block_size, dtype="float32", always_2d=True)
                if not len(block):
                    break
                mono = block[:, 0].copy() if block.shape[1] == 1 else block.mean(axis=1)
                yield offset / self.SAMPLE_RATE, mono
                offset += len(mono)

    def transcribe(self, audio_path):
        start_time = time.perf_counter()
        # The existing extractor emits 16 kHz PCM WAV. Preserve the original
        # single-call path for short audio and formats handled only by Whisper.
        try:
            header = sf.info(str(audio_path))
        except (OSError, RuntimeError):
            header = None
        chunked = (header is not None and header.samplerate == self.SAMPLE_RATE
                   and header.frames > self.SAMPLE_RATE * self.CHUNK_SECONDS)
        if chunked:
            duration = header.frames / header.samplerate
            inputs = self._audio_chunks(audio_path)
            print(f"[TRANSCRIPTION] Bounded {self.CHUNK_SECONDS}s audio chunks ({duration:.0f}s total)", flush=True)
        else:
            duration = None
            inputs = iter([(0.0, audio_path)])
        language = self.language
        reported_language = language
        result = {"language": language, "duration": duration, "segments": []}
        last_progress = -1
        for offset, audio in inputs:
            segments, info = self._model_transcribe(audio, language)
            if duration is None:
                duration = info.duration
                result["duration"] = duration
            if reported_language is None or not chunked:
                reported_language = info.language
                result["language"] = reported_language
            end_limit = offset + len(audio) / self.SAMPLE_RATE if chunked else None

            def absolute_time(value):
                t = offset + float(value)
                return min(end_limit, max(offset, t)) if end_limit is not None else t

            had_speech = False
            for segment in segments:
                had_speech = True
                start, end = absolute_time(segment.start), absolute_time(segment.end)
                if chunked and end <= start:
                    continue
                progress = min(99, int(100 * end / max(.001, duration)))
                if progress > last_progress:
                    print(f"[TRANSCRIPTION] {progress}% audio timeline ({end:.0f}/{duration:.0f}s)", flush=True)
                    last_progress = progress
                words = []
                for word in segment.words or []:
                    ws, we = absolute_time(word.start), absolute_time(word.end)
                    if chunked and we <= ws:
                        continue
                    words.append({"word": word.word.strip(), "start": ws,
                                  "end": we, "probability": word.probability})
                result["segments"].append({"start": start, "end": end,
                                           "text": segment.text.strip(), "words": words})
                print(f"[{start:.2f}s - {end:.2f}s] {segment.text}")
            if chunked:
                if self.language is None and language is None and had_speech:
                    language = info.language
                    result["language"] = language
                progress = min(99, int(100 * end_limit / max(.001, duration)))
                if progress > last_progress:
                    print(f"[TRANSCRIPTION] {progress}% audio timeline ({end_limit:.0f}/{duration:.0f}s)", flush=True)
                    last_progress = progress
                # Release per-chunk audio and exhausted generator before reading next block.
                del segments, audio
        print("[TRANSCRIPTION] 100% complete", flush=True)
        elapsed = time.perf_counter() - start_time
        result["processing_time"] = round(elapsed, 2)
        print(f"\n[SUCCESS] Transcription completed in {elapsed:.2f} seconds")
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