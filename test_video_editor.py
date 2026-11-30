import json
import time

import yaml

from pipeline.video_editor import VideoEditor


print("=" * 65)
print("CLIPFORGE AI — AUTOMATIC SHORTS GENERATOR")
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


with open(
    "data/highlights/speed_test.json",
    encoding="utf-8"
) as file:

    highlights = json.load(file)


editor = VideoEditor(config)


results = editor.render_all(
    "data/raw/speed_test.mp4",
    transcript,
    highlights,
    "output/clips"
)


editor.save_report(
    results,
    "output/metadata/render_report.json"
)


elapsed = time.perf_counter() - start_time


print("\n" + "=" * 65)
print("AUTOMATIC SHORTS GENERATION COMPLETED")
print("=" * 65)

print(f"Clips generated: {len(results)}")

print(f"Total processing time: {elapsed:.2f}s")


for result in results:

    print(
        f"\nShort #{result['rank']}"
    )

    print(
        f"Duration: {result['duration']:.2f}s"
    )

    print(
        f"Score: {result['score']:.4f}"
    )

    print(
        f"Encoder: {result['encoder']}"
    )

    print(
        f"File: {result['video']}"
    )