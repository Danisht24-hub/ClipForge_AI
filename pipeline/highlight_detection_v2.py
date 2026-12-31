import numpy as np
from bisect import bisect_left, bisect_right

from pipeline.highlight_detection import HighlightDetector
from pipeline.content_analysis import ContentAnalyzer


class HighlightDetectorV2(HighlightDetector):

    def __init__(self, config):

        super().__init__(config)

        self.analyzer = ContentAnalyzer()

        self.candidate_durations = config.get(
            "candidate_durations",
            [20, 30, 40, 50, 60]
        )

        self.repetition_weight = config.get(
            "repetition_penalty_weight",
            0.15
        )

        self.max_text_similarity = config.get(
            "max_text_similarity",
            0.70
        )

    def _prepare_index(self,transcript):
        words=[w for s in transcript.get('segments',[]) for w in self._segment_words(s)]
        times=[(w['start']+w['end'])/2 for w in words]
        self._index_ref=transcript
        self._words=words; self._midpoints=times
        self._ordered=all(a<=b for a,b in zip(times,times[1:]))
        self._starts=sorted(s['start'] for s in transcript.get('segments',[]))
        self._ends=sorted(s['end'] for s in transcript.get('segments',[]))

    def get_words(self,transcript,start,end):
        if getattr(self,'_index_ref',None) is transcript and self._ordered:
            return self._words[bisect_left(self._midpoints,start):bisect_left(self._midpoints,end)]
        return super().get_words(transcript,start,end)

    @staticmethod
    def _nearest(values,x):
        i=bisect_left(values,x)
        return min((abs(values[j]-x) for j in (i-1,i) if 0<=j<len(values)),default=float('inf'))

    # ----------------------------------
    # Score candidate clip
    # ----------------------------------

    def score_window(
        self,
        start,
        end,
        transcript,
        audio_features
    ):

        duration = end - start

        if duration <= 0:
            return None

        words = self.get_words(
            transcript,
            start,
            end
        )

        if not words:
            return None

        text = " ".join(
            word["word"].strip()
            for word in words
        )

        timestamps = audio_features[
            "timestamps"
        ]

        energy = audio_features[
            "energy"
        ]

        # Audio feature timestamps are generated on an increasing clock.
        a,b=np.searchsorted(timestamps,[start,end],side='left')
        window_energy = energy[a:b]

        if len(window_energy) == 0:
            return None

        audio_score = float(
            np.mean(window_energy)
        )

        peak_score = min(
            float(
                np.mean(
                    window_energy >= 0.85
                )
            ) * 3,
            1.0
        )

        speech_density = min(
            len(words) / duration / 3,
            1.0
        )

        confidence = float(
            np.mean([
                word.get(
                    "probability", 0.5
                )
                for word in words
            ])
        )

        segments = transcript["segments"]

        if getattr(self,'_index_ref',None) is transcript:
            start_distance=self._nearest(self._starts,start)
            end_distance=self._nearest(self._ends,end)
        else:
            start_distance=min(abs(start-s['start']) for s in segments)
            end_distance=min(abs(end-s['end']) for s in segments)

        boundary_quality = float(
            (
                np.exp(-start_distance)
                + np.exp(-end_distance)
            ) / 2
        )

        content = self.analyzer.analyse(text)

        features = {

            "audio_energy":
                audio_score,

            "audio_peaks":
                peak_score,

            "speech_density":
                speech_density,

            "confidence":
                confidence,

            "boundary_quality":
                boundary_quality,

            "hook_strength":
                content["hook_strength"],

            "information_density":
                content["information_density"],

            "narrative_structure":
                content["narrative_structure"],

            "emotional_significance":
                content["emotional_significance"]
        }

        total_weight = sum(
            self.weights.values()
        )

        raw_score = sum(
            features[name] * weight

            for name, weight
            in self.weights.items()
        ) / total_weight

        penalty = (
            content["repetition_penalty"]
            * self.repetition_weight
        )

        final_score = self._apply_retention_bonuses(
            raw_score - penalty, start, duration, words, text, timestamps, window_energy, peak_score, energy
        )

        return {

            "start": round(float(start), 3),

            "end": round(float(end), 3),

            "duration": round(duration, 3),

            "score": round(final_score, 4),

            "raw_score": round(raw_score, 4),

            "repetition_penalty": round(
                penalty, 4
            ),

            "word_count": len(words),

            "transcript": text,

            "features": {

                name: round(value, 4)

                for name, value
                in features.items()
            }
        }

    # ----------------------------------
    # Main V2 detection engine
    # ----------------------------------

    def detect(
        self,
        transcript,
        audio_path
    ):

        print(
            "[INFO] Highlight Detection V2"
        )

        duration = transcript["duration"]
        self._prepare_index(transcript)

        audio_features = (
            self.load_audio_features(
                audio_path
            )
        )

        candidates = []

        print(
            "[INFO] Analysing content..."
        )

        for window_size in (
            self.candidate_durations
        ):

            for start in np.arange(
                0,
                duration,
                self.scan_step
            ):

                end = min(
                    start + window_size,
                    duration
                )

                if (
                    end - start
                    < self.min_duration
                ):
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

                if candidate is None:
                    continue

                if (
                    candidate["score"]
                    >= self.min_score
                ):

                    candidates.append(
                        candidate
                    )

        candidates.sort(
            key=lambda clip: clip["score"],
            reverse=True
        )

        selected = []

        rejected_overlap = 0
        rejected_similarity = 0

        for candidate in candidates:

            overlapping = any(

                self.overlap_ratio(
                    candidate,
                    existing
                ) > self.max_overlap

                for existing in selected
            )

            if overlapping:

                rejected_overlap += 1

                continue

            similar = any(

                self.analyzer.text_similarity(

                    candidate["transcript"],

                    existing["transcript"]

                ) > self.max_text_similarity

                for existing in selected
            )

            if similar:

                rejected_similarity += 1

                continue

            selected.append(candidate)

            if len(selected) >= self.max_clips:
                break

        for rank, candidate in enumerate(
            selected,
            start=1
        ):

            candidate["rank"] = rank

        print(
            f"[SUCCESS] Qualifying candidates: "
            f"{len(candidates)}"
        )

        print(
            f"[INFO] Overlap rejections: "
            f"{rejected_overlap}"
        )

        print(
            f"[INFO] Similarity rejections: "
            f"{rejected_similarity}"
        )

        print(
            f"[SUCCESS] Selected highlights: "
            f"{len(selected)}"
        )

        return selected