import json
import time

import yaml

from pipeline.highlight_detection_v2 import (
    HighlightDetectorV2
)


print("=" * 65)

print("CLIPFORGE AI — HIGHLIGHT DETECTION V2")

print("=" * 65)


start_time = time.perf_counter()


with open(
    "config.yaml",
    encoding="utf-8"
) as file:

    config = yaml.safe_load(file)


with open(
    "data/transcripts/speed_test.json",
    encoding="utf-8"
) as file:

    transcript = json.load(file)


detector = HighlightDetectorV2(
    config["highlights_v2"]
)


highlights = detector.detect(

    transcript,

    "data/audio/speed_test.wav"
)


detector.save(

    highlights,

    "data/highlights/speed_test_v2.json"
)


print("\n" + "=" * 65)

print("RANKED HIGHLIGHTS V2")

print("=" * 65)


for clip in highlights:

    print(f"\nHIGHLIGHT #{clip['rank']}")

    print(
        f"Start: {clip['start']:.2f}s"
    )

    print(
        f"End: {clip['end']:.2f}s"
    )

    print(
        f"Duration: {clip['duration']:.2f}s"
    )

    print(
        f"Final score: {clip['score']:.4f}"
    )

    print(
        f"Raw score: {clip['raw_score']:.4f}"
    )

    print(
        f"Repetition penalty: "
        f"{clip['repetition_penalty']:.4f}"
    )

    print("\nFeature scores:")

    for name, value in (
        clip["features"].items()
    ):

        print(
            f"  {name}: {value:.4f}"
        )

    print("\nTranscript:")

    print(clip["transcript"])

    print("-" * 65)


elapsed = (
    time.perf_counter() - start_time
)

print(
    f"\nProcessing time: {elapsed:.2f}s"
)