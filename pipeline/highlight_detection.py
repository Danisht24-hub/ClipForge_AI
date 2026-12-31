import json
import re
from pathlib import Path

import numpy as np
import soundfile as sf


class HighlightDetector:

    def __init__(self, config):

        self.config = config

        self.min_duration = config.get("min_duration", 20)
        self.max_duration = config.get("max_duration", 45)
        self.preferred_duration = config.get(
            "preferred_duration", 35
        )

        self.max_clips = config.get("max_clips", 5)
        self.scan_step = config.get("scan_step", 5)
        self.min_score = config.get("min_score", 0.35)
        self.max_overlap = config.get("max_overlap", 0.20)

        self.boundary_tolerance = config.get(
            "boundary_tolerance", 3
        )

        self.hop_seconds = config.get(
            "audio_hop_seconds", 0.25
        )

        self.weights = config["weights"]

        self.keywords = config.get(
            "reaction_keywords", []
        )

        self.sound_profile = str(
            config.get("sound_profile") or ""
        ).strip().lower()

    # -------------------------------------
    # Load audio
    # -------------------------------------

    def load_audio_features(self, audio_path):

        print("[INFO] Analysing audio intensity...")

        rms_values = []
        with sf.SoundFile(str(audio_path)) as stream:
            sample_rate = stream.samplerate
            hop = max(
                1,
                int(sample_rate * self.hop_seconds)
            )
            block_frames = hop * 64
            while True:
                block = stream.read(block_frames, dtype="float32", always_2d=False)
                if len(block) == 0:
                    break
                if block.ndim > 1:
                    block = block.mean(axis=1)
                for i in range(0, len(block), hop):
                    chunk = block[i:i + hop]
                    rms_values.append(np.sqrt(np.mean(chunk ** 2)))

        if not rms_values:
            raise ValueError("Audio file is empty.")

        rms = np.asarray(rms_values)

        low = np.percentile(rms, 10)
        high = np.percentile(rms, 95)

        if high - low < 1e-8:
            normalized = np.zeros_like(rms)

        else:
            normalized = np.clip(
                (rms - low) / (high - low),
                0,
                1
            )

        timestamps = (
            np.arange(len(rms))
            * hop / sample_rate
        )

        return {
            "timestamps": timestamps,
            "energy": normalized
        }

    # -------------------------------------
    # Extract dialogue within a window
    # -------------------------------------

    @staticmethod
    def _segment_words(segment):
        raw_words = [
            w for w in segment.get("words", [])
            if str(w.get("word", "")).strip() and float(w.get("end", 0)) > float(w.get("start", 0))
        ]
        if raw_words:
            return raw_words
        text = str(segment.get("text") or "").strip()
        try:
            s_start = float(segment["start"])
            s_end = float(segment["end"])
        except (KeyError, TypeError, ValueError):
            return []
        if not text or s_end <= s_start:
            return []
        tokens = [t for t in text.split() if t.strip()]
        if not tokens:
            return []
        step = (s_end - s_start) / len(tokens)
        return [
            {
                "word": tok,
                "start": round(s_start + i * step, 3),
                "end": round(s_start + (i + 1) * step, 3),
                "probability": 0.5,
            }
            for i, tok in enumerate(tokens)
        ]

    @classmethod
    def get_words(cls, transcript, start, end):

        words = []

        for segment in transcript.get("segments", []):

            for word in cls._segment_words(segment):

                midpoint = (
                    word["start"] + word["end"]
                ) / 2

                if start <= midpoint < end:
                    words.append(word)

        return words

    # -------------------------------------
    # Reaction keyword scoring
    # -------------------------------------

    def keyword_score(self, text):

        text = text.lower()

        matches = 0

        for keyword in self.keywords:

            kw = keyword.lower().strip()
            if not kw:
                continue
            if re.search(r"[\u0900-\u097F]", kw):
                pattern = re.escape(kw)
            else:
                pattern = (
                    r"\b"
                    + re.escape(kw)
                    + r"\b"
                )

            matches += len(
                re.findall(pattern, text)
            )

        return float(
            1 - np.exp(-matches / 3)
        )

    # -------------------------------------
    # Adjust clip boundaries
    # -------------------------------------

    def adjust_boundaries(
        self,
        transcript,
        start,
        end
    ):

        segments = transcript.get("segments", [])
        duration = float(transcript.get("duration") or end)

        start_candidates = []
        end_candidates = []
        for idx, s in enumerate(segments):
            s_start = float(s.get("start", 0))
            s_end = float(s.get("end", 0))
            if abs(s_start - start) <= self.boundary_tolerance:
                prev_ended = (
                    idx == 0
                    or str(segments[idx - 1].get("text", "")).strip().endswith((".", "!", "?", "।"))
                )
                start_candidates.append((0 if prev_ended else 1, abs(s_start - start), s_start))
            if abs(s_end - end) <= self.boundary_tolerance:
                is_sentence_end = str(s.get("text", "")).strip().endswith((".", "!", "?", "।"))
                end_candidates.append((0 if is_sentence_end else 1, abs(s_end - end), s_end))

        adjusted_start = min(start_candidates, default=(0, 0, start))[2]
        raw_end_snapped = min(end_candidates, default=(0, 0, end))[2]

        adjusted_start = max(
            0.0, adjusted_start - 0.06
        )

        adjusted_end = min(
            duration, raw_end_snapped + 0.40
        )

        # If padding pushed length slightly above max_duration, clamp tail first instead of losing boundary alignment.
        if (adjusted_end - adjusted_start) > self.max_duration:
            clamped_end = adjusted_start + self.max_duration
            if raw_end_snapped <= clamped_end + 0.15:
                adjusted_end = min(duration, clamped_end)
            else:
                earlier_ends = sorted(
                    (c[2] for c in end_candidates if self.min_duration <= (c[2] - adjusted_start) <= self.max_duration),
                    reverse=True,
                )
                if earlier_ends:
                    adjusted_end = min(duration, earlier_ends[0] + min(0.40, self.max_duration - (earlier_ends[0] - adjusted_start)))

        # Trim leading dead air / filler words so clips open with immediate spoken punch.
        fillers = {"um", "uh", "umm", "ah", "so", "and", "well", "like", "okay", "ok", "yeah", "मतलब", "अरे", "हम्म"}
        words_in_win = self.get_words(transcript, adjusted_start, adjusted_end)
        for word in words_in_win:
            tok = str(word.get("word", "")).strip(" .,!?;:-।\"'").lower()
            if not tok or tok in fillers:
                continue
            lead_gap = float(word["start"]) - adjusted_start
            if 0.18 < lead_gap <= 2.5:
                trimmed_start = max(0.0, float(word["start"]) - 0.04)
                if self.min_duration <= (adjusted_end - trimmed_start) <= self.max_duration:
                    adjusted_start = trimmed_start
            break

        length = adjusted_end - adjusted_start

        if not (
            self.min_duration
            <= length
            <= self.max_duration
        ):
            return start, end

        return adjusted_start, adjusted_end

    # -------------------------------------
    # Evaluate candidate clip
    # -------------------------------------

    def score_window(
        self,
        start,
        end,
        transcript,
        audio_features
    ):

        duration = end - start

        words = self.get_words(
            transcript,
            start,
            end
        )

        if not words:
            return None

        text = " ".join(
            w["word"] for w in words
        )

        timestamps = audio_features["timestamps"]
        energy = audio_features["energy"]

        mask = (
            (timestamps >= start)
            & (timestamps < end)
        )

        window_energy = energy[mask]

        if len(window_energy) == 0:
            return None

        # 1. Average audio energy

        energy_score = float(
            np.mean(window_energy)
        )

        # 2. High-intensity audio peaks

        peak_score = float(
            np.mean(window_energy >= 0.85)
        )

        peak_score = min(
            peak_score * 3, 1.0
        )

        # 3. Reaction keywords

        reaction_score = self.keyword_score(text)

        # 4. Speech density

        words_per_second = len(words) / duration

        speech_score = min(
            words_per_second / 3,
            1.0
        )

        # 5. Transcription confidence

        confidence_score = float(
            np.mean([
                w.get("probability", 0.5)
                for w in words
            ])
        )

        # 6. Dialogue boundary quality

        segments = transcript.get("segments", [])

        start_distance = min(
            (abs(start - s["start"]) for s in segments),
            default=float("inf"),
        )

        end_distance = min(
            (abs(end - s["end"]) for s in segments),
            default=float("inf"),
        )

        boundary_score = (
            np.exp(-start_distance)
            + np.exp(-end_distance)
        ) / 2

        features = {
            "audio_energy": energy_score,
            "audio_peaks": peak_score,
            "reaction_keywords": reaction_score,
            "speech_density": speech_score,
            "confidence": confidence_score,
            "boundary_quality": float(
                boundary_score
            )
        }

        total_weight = sum(
            self.weights.values()
        )

        final_score = sum(
            features[name] * weight
            for name, weight
            in self.weights.items()
        ) / total_weight

        final_score = self._apply_retention_bonuses(
            final_score, start, duration, words, text, timestamps, window_energy, peak_score, energy
        )

        return {
            "start": round(float(start), 3),
            "end": round(float(end), 3),
            "duration": round(float(duration), 3),
            "score": round(float(final_score), 4),
            "word_count": len(words),
            "transcript": text,
            "features": {
                key: round(value, 4)
                for key, value in features.items()
            }
        }

    def _apply_retention_bonuses(self, score, start, duration, words, text, timestamps, window_energy, peak_score, all_energy=None):
        """Reward hook strength, active vocal momentum, climax endings, and genre fit."""
        final_score = float(score)
        if all_energy is not None and len(timestamps):
            open_mask = (timestamps >= start) & (timestamps < start + 2.5)
            if np.any(open_mask):
                open_energy = float(np.mean(all_energy[open_mask]))
                if open_energy >= 0.55:
                    final_score = min(1.0, final_score + 0.04)
                elif open_energy < 0.22:
                    final_score = max(0.0, final_score - 0.04)

        active_ratio = float(np.mean(window_energy >= 0.18))
        if active_ratio < 0.45:
            final_score = max(0.0, final_score - 0.10)
        elif active_ratio >= 0.72:
            final_score = min(1.0, final_score + 0.03)

        if len(window_energy) >= 8:
            mid = len(window_energy) // 2
            q_end = (len(window_energy) * 3) // 4
            if float(np.mean(window_energy[q_end:])) > float(np.mean(window_energy[:mid])):
                final_score = min(1.0, final_score + 0.025)

        lower_text = text.lower()
        opening_words = " ".join(w["word"] for w in words[:15]).lower()
        if any(q in opening_words for q in ("?", "!", "what", "why", "how", "never", "secret", "crazy", "wait", "क्यों", "क्या", "कैसे")) or re.search(r"\b\d+\b", opening_words):
            final_score = min(1.0, final_score + 0.04)
        if text.strip().endswith((".", "!", "?", "।")):
            final_score = min(1.0, final_score + 0.02)

        if self.sound_profile == "comedy":
            if peak_score >= 0.30 or "?" in text or "!" in text:
                final_score = min(1.0, final_score + 0.035)
            if 22.0 <= duration <= 38.0:
                final_score = min(1.0, final_score + 0.02)
        elif self.sound_profile == "phonk":
            if re.search(r"\b(truth|secret|never|mistake|rich|million|crore|discipline|believe|success|why)\b|सच|असली|करोड़", lower_text):
                final_score = min(1.0, final_score + 0.04)
        elif self.sound_profile == "mystery":
            if re.search(r"\b(wait|secret|hidden|survived|happened|impossible|days|look|found|what)\b|देखो|क्या|राज़", lower_text):
                final_score = min(1.0, final_score + 0.04)

        if any(p in lower_text for p in ("thank you for watching", "thanks for watching", "like and subscribe", "till the end", "see you in the next", "hit the bell")):
            final_score = max(0.0, final_score - 0.25)
        if 24.0 <= duration <= 44.0:
            final_score = min(1.0, final_score + 0.04)
        elif duration > 48.0:
            final_score = max(0.0, final_score - 0.05)
        return float(np.clip(final_score, 0.0, 1.0))

    # -------------------------------------
    # Prevent duplicate highlights
    # -------------------------------------

    @staticmethod
    def overlap_ratio(first, second):

        intersection = max(
            0,
            min(first["end"], second["end"])
            - max(first["start"], second["start"])
        )

        shortest = min(
            first["duration"],
            second["duration"]
        )

        return (
            intersection / shortest
            if shortest > 0 else 0
        )

    # -------------------------------------
    # Main detection pipeline
    # -------------------------------------

    def detect(self, transcript, audio_path):

        duration = transcript["duration"]

        audio_features = self.load_audio_features(
            audio_path
        )

        candidates = []

        window_sizes = sorted(set([
            self.min_duration,
            self.preferred_duration,
            self.max_duration
        ]))

        print("[INFO] Scanning candidate highlights...")

        for window_size in window_sizes:

            for start in np.arange(
                0,
                duration,
                self.scan_step
            ):

                end = min(
                    start + window_size,
                    duration
                )

                if end - start < self.min_duration:
                    continue

                start_adjusted, end_adjusted = (
                    self.adjust_boundaries(
                        transcript,
                        start,
                        end
                    )
                )

                candidate = self.score_window(
                    start_adjusted,
                    end_adjusted,
                    transcript,
                    audio_features
                )

                if candidate is not None:

                    if candidate["score"] >= self.min_score:
                        candidates.append(candidate)

        candidates.sort(
            key=lambda x: x["score"],
            reverse=True
        )

        selected = []

        for candidate in candidates:

            duplicate = any(
                self.overlap_ratio(
                    candidate, existing
                ) > self.max_overlap
                for existing in selected
            )

            if duplicate:
                continue

            selected.append(candidate)

            if len(selected) >= self.max_clips:
                break

        for index, clip in enumerate(
            selected, start=1
        ):
            clip["rank"] = index

        print(
            f"[SUCCESS] Evaluated "
            f"{len(candidates)} qualifying candidates"
        )

        print(
            f"[SUCCESS] Selected "
            f"{len(selected)} highlights"
        )

        return selected

    # -------------------------------------
    # Save highlight results
    # -------------------------------------

    @staticmethod
    def save(highlights, output_path):

        output_path = Path(output_path)

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        output_path.write_text(
            json.dumps(
                highlights,
                indent=4,
                ensure_ascii=False
            ),
            encoding="utf-8"
        )

        print(
            f"[SUCCESS] Highlights saved: "
            f"{output_path}"
        )