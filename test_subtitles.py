from pathlib import Path

import yaml

from pipeline.subtitles import SubtitleGenerator


print("=" * 60)
print("CLIPFORGE AI — SUBTITLE ENGINE TEST")
print("=" * 60)


with open(
    "config.yaml",
    encoding="utf-8"
) as file:

    config = yaml.safe_load(file)


generator = SubtitleGenerator(
    config["subtitles"]
)

transcript_path = Path(
    "data/transcripts/speed_test.json"
)

transcript = generator.load_transcript(
    transcript_path
)


generator.generate_ass(
    transcript,
    "output/subtitles/speed_test.ass"
)

generator.generate_srt(
    transcript,
    "output/subtitles/speed_test.srt"
)


print("\nSUBTITLE GENERATION COMPLETED")