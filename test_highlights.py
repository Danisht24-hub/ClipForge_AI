import json

import yaml

from pipeline.highlight_detection import HighlightDetector


print("=" * 65)
print("CLIPFORGE AI — AUTOMATIC HIGHLIGHT DETECTION")
print("=" * 65)


with open("config.yaml", encoding="utf-8") as file:
    config = yaml.safe_load(file)


with open(
    "data/transcripts/speed_test.json",
    encoding="utf-8"
) as file:
    transcript = json.load(file)


detector = HighlightDetector(
    config["highlights"]
)


highlights = detector.detect(
    transcript,
    "data/audio/speed_test.wav"
)


detector.save(
    highlights,
    "data/highlights/speed_test.json"
)


print("\n" + "=" * 65)
print("RANKED HIGHLIGHTS")
print("=" * 65)


for clip in highlights:

    print(f"\nHIGHLIGHT #{clip['rank']}")

    print(f"Start: {clip['start']:.2f}s")
    print(f"End: {clip['end']:.2f}s")
    print(f"Duration: {clip['duration']:.2f}s")

    print(
        f"Highlight score: "
        f"{clip['score']:.4f}"
    )

    print("\nFeature scores:")

    for name, value in clip["features"].items():
        print(f"  {name}: {value:.4f}")

    print("\nTranscript:")

    print(clip["transcript"])

    print("-" * 65)
    