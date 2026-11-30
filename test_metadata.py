import json
import argparse

import yaml

from pipeline.metadata_generator import (
    MetadataGenerator
)


parser = argparse.ArgumentParser()

parser.add_argument(
    "--category",
    default="general"
)

parser.add_argument(
    "--source-credit",
    default=None
)

args = parser.parse_args()


with open("config.yaml", encoding="utf-8") as file:

    config = yaml.safe_load(file)


with open(
    "output/metadata/speed_test_v1_report.json",
    encoding="utf-8"
) as file:

    report = json.load(file)


with open(
    "data/highlights/speed_test_v1_5.json",
    encoding="utf-8"
) as file:

    highlights = json.load(file)


generator = MetadataGenerator(
    config["metadata"]
)


metadata = generator.generate_all(

    report["clips"],

    highlights,

    category=args.category,

    source_credit=args.source_credit
)


generator.save(

    metadata,

    "output/metadata/speed_test_publish.json"
)


print("\n" + "=" * 65)

print("GENERATED SHORTS METADATA")

print("=" * 65)


for item in metadata:

    print(f"\nShort #{item['rank']}")

    print(f"Title: {item['title']}")

    print(f"\nDescription:\n{item['description']}")

    print(f"\nHashtags: {item['hashtags']}")

    print(f"Status: {item['publishing_status']}")

    print("-" * 65)