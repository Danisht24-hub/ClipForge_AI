import json
import time

import yaml

from pipeline.visual_analysis import VisualAnalyzer


start_time = time.perf_counter()

with open("config.yaml", encoding="utf-8") as file:

    config = yaml.safe_load(file)


analyzer = VisualAnalyzer(
    config["visual_analysis"]
)


result = analyzer.analyse(
    "data/raw/speed_test.mp4"
)


analyzer.save(
    result,
    "data/visual/speed_test.json"
)


print("\n" + "=" * 60)
print("VISUAL ANALYSIS RESULTS")
print("=" * 60)

print(
    "Sampled frames:",
    result["sampled_frames"]
)

print(
    "Average motion:",
    result["average_motion"]
)

print(
    "Motion spikes:",
    result["motion_spikes"]
)

print(
    "Scene changes:",
    result["scene_changes"]
)


with open(
    "data/highlights/speed_test_v2.json",
    encoding="utf-8"
) as file:

    highlights = json.load(file)


print("\n" + "=" * 60)
print("HIGHLIGHT VISUAL SCORES")
print("=" * 60)


for clip in highlights:

    scores = analyzer.score_window(

        result,

        clip["start"],

        clip["end"]
    )

    print(f"\nHighlight #{clip['rank']}")

    print(
        f"Time: {clip['start']:.2f}"
        f"–{clip['end']:.2f}s"
    )

    print(
        "Transcript score:",
        clip["score"]
    )

    for name, score in scores.items():

        print(f"{name}: {score:.4f}")


print(
    f"\nProcessing time: "
    f"{time.perf_counter() - start_time:.2f}s"
)