import json
from pathlib import Path

import cv2
import numpy as np


class VisualAnalyzer:

    def __init__(self, config):

        self.config = config

        self.sample_interval = config.get(
            "sample_interval", 0.5
        )

        self.analysis_width = config.get(
            "analysis_width", 320
        )

        self.motion_threshold = config.get(
            "motion_threshold", 0.05
        )

        self.scene_threshold = config.get(
            "scene_change_threshold", 0.45
        )

        self.smoothing_window = config.get(
            "smoothing_window", 5
        )

    def preprocess(self, frame):

        height, width = frame.shape[:2]

        scale = min(
            1.0,
            self.analysis_width / width
        )

        resized = cv2.resize(
            frame,
            (
                max(1, int(width * scale)),
                max(1, int(height * scale))
            )
        )

        gray = cv2.cvtColor(
            resized,
            cv2.COLOR_BGR2GRAY
        )

        gray = cv2.GaussianBlur(
            gray,
            (5, 5),
            0
        )

        return resized, gray

    @staticmethod
    def calculate_motion(previous, current):

        difference = cv2.absdiff(
            previous,
            current
        )

        return float(
            np.mean(difference) / 255.0
        )

    @staticmethod
    def calculate_histogram(frame):

        hsv = cv2.cvtColor(
            frame,
            cv2.COLOR_BGR2HSV
        )

        histogram = cv2.calcHist(
            [hsv],
            [0, 1],
            None,
            [32, 32],
            [0, 180, 0, 256]
        )

        histogram = cv2.normalize(
            histogram,
            None,
            alpha=1,
            norm_type=cv2.NORM_L1
        )

        return histogram

    @staticmethod
    def histogram_distance(first, second):

        return float(
            cv2.compareHist(
                first,
                second,
                cv2.HISTCMP_BHATTACHARYYA
            )
        )

    def analyse(self, video_path):

        capture = cv2.VideoCapture(
            str(video_path)
        )

        if not capture.isOpened():

            raise RuntimeError(
                f"Cannot open {video_path}"
            )

        fps = capture.get(
            cv2.CAP_PROP_FPS
        )

        frame_count = capture.get(
            cv2.CAP_PROP_FRAME_COUNT
        )

        if fps <= 0:

            capture.release()

            raise RuntimeError(
                "Invalid video FPS"
            )

        duration = frame_count / fps

        previous_gray = None
        previous_histogram = None

        samples = []

        print(
            "[INFO] Analysing visual activity..."
        )

        try:

            # Decode forward once, avoiding repeated expensive keyframe seeks.
            # Sampling is on the nominal frame clock, as in the previous implementation.
            frame_index = -1
            for timestamp in np.arange(0, duration, self.sample_interval):
                target = min(int(frame_count)-1, max(0, round(float(timestamp)*fps)))
                if target <= frame_index:
                    continue
                if (self.config.get('sparse_seek') and target-frame_index>max(1,round(fps*2))
                        and capture.set(cv2.CAP_PROP_POS_FRAMES,target)):
                    success,frame=capture.read()
                    frame_index=target
                else:
                    while frame_index < target:
                        if not capture.grab(): break
                        frame_index += 1
                    if frame_index != target: break
                    success, frame = capture.retrieve()
                if not success:
                    continue

                resized, gray = self.preprocess(
                    frame
                )

                histogram = (
                    self.calculate_histogram(
                        resized
                    )
                )

                motion = 0.0
                scene_difference = 0.0

                if previous_gray is not None:

                    motion = (
                        self.calculate_motion(
                            previous_gray,
                            gray
                        )
                    )

                    scene_difference = (
                        self.histogram_distance(
                            previous_histogram,
                            histogram
                        )
                    )

                samples.append({

                    "timestamp": round(
                        float(timestamp), 3
                    ),

                    "motion": round(
                        motion, 6
                    ),

                    "scene_difference": round(
                        scene_difference, 6
                    ),

                    "motion_spike": bool(
                        motion >= self.motion_threshold
                    ),

                    "scene_change": bool(
                        scene_difference
                        >= self.scene_threshold
                    )
                })

                previous_gray = gray

                previous_histogram = histogram

                if len(samples) % 50 == 0:

                    print(
                        f"[INFO] Analysed "
                        f"{len(samples)} frames"
                    )

        finally:

            capture.release()

        if not samples:
            raise RuntimeError("No frames analysed")

        motion_values = np.array([
            sample["motion"]
            for sample in samples
        ])

        # Relative normalization

        low = np.percentile(
            motion_values, 10
        )

        high = np.percentile(
            motion_values, 95
        )

        if high - low > 1e-8:

            normalized_motion = np.clip(
                (motion_values - low)
                / (high - low),
                0,
                1
            )

        else:

            normalized_motion = np.zeros_like(
                motion_values
            )

        # Smooth motion measurements

        window = max(
            1,
            min(
                self.smoothing_window,
                len(samples)
            )
        )

        kernel = np.ones(window) / window

        smoothed = np.convolve(
            normalized_motion,
            kernel,
            mode="same"
        )

        for index, sample in enumerate(samples):

            sample["normalized_motion"] = round(
                float(normalized_motion[index]),
                6
            )

            sample["smoothed_motion"] = round(
                float(smoothed[index]),
                6
            )

        return {

            "video": str(video_path),

            "duration": duration,

            "sample_interval":
                self.sample_interval,

            "sampled_frames": len(samples),

            "average_motion": round(
                float(np.mean(motion_values)), 6
            ),

            "motion_spikes": sum(
                sample["motion_spike"]
                for sample in samples
            ),

            "scene_changes": sum(
                sample["scene_change"]
                for sample in samples
            ),

            "samples": samples
        }

    def score_window(
        self,
        result,
        start,
        end
    ):

        samples = [

            sample

            for sample in result["samples"]

            if start <= sample["timestamp"] < end
        ]

        if not samples:

            return {

                "visual_score": 0.0,
                "motion_score": 0.0,
                "scene_score": 0.0,
                "spike_score": 0.0
            }

        motion_score = float(

            np.mean([

                sample["normalized_motion"]

                for sample in samples
            ])
        )

        scene_score = min(

            sum(
                sample["scene_change"]
                for sample in samples
            ) / 5,

            1.0
        )

        spike_score = min(

            np.mean([

                sample["motion_spike"]

                for sample in samples

            ]) * 3,

            1.0
        )

        weights = self.config.get(

            "weights",

            {
                "motion": 0.45,
                "scene_change": 0.25,
                "motion_spikes": 0.30
            }
        )

        visual_score = (

            motion_score * weights["motion"]

            + scene_score * weights["scene_change"]

            + spike_score * weights["motion_spikes"]

        ) / sum(weights.values())

        return {

            "visual_score": round(
                float(visual_score), 4
            ),

            "motion_score": round(
                motion_score, 4
            ),

            "scene_score": round(
                float(scene_score), 4
            ),

            "spike_score": round(
                float(spike_score), 4
            )
        }

    @staticmethod
    def save(result, output_path):

        output_path = Path(output_path)

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        output_path.write_text(
            json.dumps(result, indent=4),
            encoding="utf-8"
        )

        print(
            f"[SUCCESS] Saved: {output_path}"
        )