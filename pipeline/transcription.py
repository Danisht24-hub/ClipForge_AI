import json
import time
from pathlib import Path

import soundfile as sf

from faster_whisper import WhisperModel


class Transcriber:
    """Whisper model wrapper.

    Model instances are reused within a single in-process ClipForgeAI lifecycle
    (e.g. direct/interactive multi-call flows). Standalone autonomous jobs spawned by
    ProcessingWorker (`pipeline.processing_executor`) and Creator Studio (`pipeline.creator_jobs`)
    run in separate fresh worker subprocesses and therefore reuse only cached disk model weights,
    not an in-memory WhisperModel instance across subprocess boundaries.
    """

    ALLOWED_LANGUAGES = ("en", "hi")
    CHUNK_SECONDS = 300
    CHUNK_OVERLAP_SECONDS = 2
    SAMPLE_RATE = 16000

    @classmethod
    def normalize_language(cls, language):
        import re
        raw = str("auto" if language is None else language).strip().lower()
        if raw in ("", "auto", "original", "detect", "autodetect"):
            return None
        if raw in ("en", "english"):
            return "en"
        if raw in ("hi", "hindi"):
            return "hi"
        if re.fullmatch(r"[a-z]{2,3}", raw):
            return raw
        raise ValueError("Language must be 'auto' (original video language) or a 2-3 letter ISO code (e.g. en, hi).")

    def __init__(
        self,
        model_size="small",
        device="cpu",
        compute_type="int8",
        language="en"
    ):

        self.language = self.normalize_language(language)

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
        import numpy as np
        with sf.SoundFile(str(audio_path)) as stream:
            if stream.samplerate != self.SAMPLE_RATE:
                raise ValueError("Chunked transcription requires 16 kHz audio")
            block_size = self.SAMPLE_RATE * self.CHUNK_SECONDS
            overlap = self.SAMPLE_RATE * int(getattr(self, "CHUNK_OVERLAP_SECONDS", 2)) if self.CHUNK_SECONDS >= 30 else 0
            offset = 0
            tail = np.empty(0, dtype="float32")
            while True:
                block = stream.read(block_size, dtype="float32", always_2d=True)
                if not len(block):
                    break
                mono = block[:, 0].copy() if block.shape[1] == 1 else block.mean(axis=1)
                if overlap and len(tail):
                    chunk = np.concatenate([tail, mono])
                    chunk_offset = (offset - len(tail)) / self.SAMPLE_RATE
                else:
                    chunk = mono
                    chunk_offset = offset / self.SAMPLE_RATE
                yield chunk_offset, chunk
                if overlap:
                    tail = mono[-overlap:].copy() if len(mono) >= overlap else mono.copy()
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
        prev_boundary = 0.0
        last_kept_end = 0.0
        last_kept_token = None
        for offset, audio in inputs:
            segments, info = self._model_transcribe(audio, language)
            if duration is None:
                duration = info.duration
                result["duration"] = duration
            detected = getattr(info, "language", None)
            if reported_language is None or not chunked:
                if self.language is None:
                    reported_language = detected or "en"
                else:
                    reported_language = self.language
                result["language"] = reported_language
            end_limit = offset + len(audio) / self.SAMPLE_RATE if chunked else None

            def absolute_time(value):
                t = offset + float(value)
                return min(end_limit, max(offset, t)) if end_limit is not None else t

            def _norm_token(text):
                return "".join(ch for ch in str(text).lower() if ch.isalnum())

            had_speech = False
            for segment in segments:
                had_speech = True
                start, end = absolute_time(segment.start), absolute_time(segment.end)
                if chunked and end <= start:
                    continue
                raw_words = list(segment.words or [])
                words = []
                trimmed_prefix = False
                if raw_words:
                    for word in raw_words:
                        ws, we = absolute_time(word.start), absolute_time(word.end)
                        wtxt = word.word.strip()
                        if chunked and we <= ws:
                            continue
                        if chunked and prev_boundary > 0:
                            wmid = 0.5 * (ws + we)
                            if wmid <= prev_boundary:
                                trimmed_prefix = True
                                continue
                            # Deduplicate repeated boundary word across overlap windows
                            norm = _norm_token(wtxt)
                            if not words and norm and last_kept_token == norm and ws <= prev_boundary + 0.5 and abs(ws - last_kept_end) <= 0.35:
                                trimmed_prefix = True
                                continue
                        words.append({"word": wtxt, "start": ws,
                                      "end": we, "probability": word.probability})
                    if chunked and prev_boundary > 0 and not words:
                        continue
                    if trimmed_prefix and words:
                        start = max(prev_boundary, words[0]["start"])
                        end = words[-1]["end"]
                        seg_text = " ".join(w["word"] for w in words if w["word"]).strip()
                    else:
                        if chunked and prev_boundary > 0:
                            start = max(prev_boundary, start)
                        seg_text = segment.text.strip()
                else:
                    if chunked and prev_boundary > 0 and 0.5 * (start + end) <= prev_boundary:
                        continue
                    if chunked and prev_boundary > 0:
                        start = max(prev_boundary, start)
                    seg_text = segment.text.strip()

                if chunked and end <= start:
                    continue
                if words:
                    last_kept_end = words[-1]["end"]
                    tok = _norm_token(words[-1]["word"])
                    if tok:
                        last_kept_token = tok
                progress = min(99, int(100 * end / max(.001, duration)))
                if progress > last_progress:
                    print(f"[TRANSCRIPTION] {progress}% audio timeline ({end:.0f}/{duration:.0f}s)", flush=True)
                    last_progress = progress
                result["segments"].append({"start": start, "end": end,
                                           "text": seg_text, "words": words})
                print(f"[{start:.2f}s - {end:.2f}s] {seg_text}")
            if chunked:
                prev_boundary = end_limit
                if self.language is None and language is None and had_speech:
                    language = detected or "en"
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