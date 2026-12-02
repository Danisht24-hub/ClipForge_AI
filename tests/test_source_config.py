from pipeline.source_config import SourceConfigManager


def main():

    print("=" * 60)
    print("CLIPFORGE AI - SOURCE CONFIGURATION TEST")
    print("=" * 60)

    manager = SourceConfigManager("sources.example.yaml")

    sources = manager.load()

    print("\nConfiguration loaded successfully.\n")

    for source in sources:

        print(f"Source ID     : {source.id}")
        print(f"Name          : {source.name}")
        print(f"Platform      : {source.platform}")
        print(f"Enabled       : {source.enabled}")
        print(f"Category      : {source.category}")
        print(f"Detector      : {source.detector}")
        print(f"Max Clips     : {source.max_clips}")
        print(f"Check Interval: {source.check_interval_seconds}s")
        print(f"Authorized    : {source.reuse_authorized}")

        print("-" * 60)

    print("\nSOURCE SUMMARY\n")

    for key, value in manager.summary().items():

        print(f"{key}: {value}")

    assert len(sources) == 2
    assert len(manager.get_enabled()) == 0
    assert len(manager.get_authorized()) == 0

    assert manager.get_source("example_gaming") is not None
    assert manager.get_source("nonexistent") is None

    print("\nAll initial configuration checks passed.")


if __name__ == "__main__":
    main()