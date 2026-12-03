from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml


@dataclass(frozen=True)
class SourceConfig:

    id: str
    name: str

    platform: str = "youtube"
    enabled: bool = False

    channel_id: Optional[str] = None
    channel_url: Optional[str] = None

    category: str = "general"
    detector: str = "v1"

    max_clips: int = 5

    min_duration_seconds: int = 120
    max_duration_seconds: int = 14400

    check_interval_seconds: int = 300

    reuse_authorized: bool = False

    source_credit: Optional[str] = None

    def validate(self):

        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("Source ID cannot be empty.")

        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError(
                f"Source '{self.id}' requires a name."
            )

        if type(self.enabled) is not bool:
            raise ValueError(
                f"Source '{self.id}': enabled must be a boolean."
            )

        if type(self.reuse_authorized) is not bool:
            raise ValueError(
                f"Source '{self.id}': reuse_authorized must be a boolean."
            )

        if self.platform != "youtube":
            raise ValueError(
                f"Unsupported platform: {self.platform}"
            )

        if self.enabled and not (
            self.channel_id or self.channel_url
        ):
            raise ValueError(
                f"Source '{self.id}' requires a channel ID or URL."
            )

        if self.enabled and self.channel_id == "REPLACE_WITH_CHANNEL_ID":
            raise ValueError(
                f"Source '{self.id}' contains a placeholder channel ID."
            )

        if self.detector not in ("v1", "v2", "v3"):
            raise ValueError(
                f"Invalid detector for source '{self.id}'."
            )

        allowed_categories = {
            "general",
            "gaming",
            "podcast",
            "educational",
            "interview",
            "comedy",
            "motivation",
            "irl",
        }

        if self.category not in allowed_categories:
            raise ValueError(
                f"Invalid category for source '{self.id}'."
            )

        numeric_fields = (
            "max_clips",
            "min_duration_seconds",
            "max_duration_seconds",
            "check_interval_seconds",
        )

        for field_name in numeric_fields:

            value = getattr(self, field_name)

            if type(value) is not int:
                raise ValueError(
                    f"Source '{self.id}': "
                    f"{field_name} must be an integer."
                )

        if self.max_clips < 1:
            raise ValueError("max_clips must be at least 1.")

        if self.min_duration_seconds < 0:
            raise ValueError("Minimum duration cannot be negative.")

        if self.max_duration_seconds < self.min_duration_seconds:
            raise ValueError(
                "Maximum duration cannot be less than minimum duration."
            )

        if self.check_interval_seconds < 60:
            raise ValueError(
                "Monitoring interval must be at least 60 seconds."
            )

        return self


class SourceConfigManager:

    def __init__(self, config_path="sources.yaml"):

        self.config_path = Path(config_path)
        self.sources = []

    def load(self):

        if not self.config_path.exists():

            raise FileNotFoundError(
                f"Source configuration not found: {self.config_path}"
            )

        with self.config_path.open(
            "r", encoding="utf-8"
        ) as file:

            data = yaml.safe_load(file)

        if not isinstance(data, dict):
            raise ValueError("Invalid source configuration format.")

        if data.get("version") != 1:
            raise ValueError("Unsupported source configuration version.")

        raw_sources = data.get("sources", [])

        if not isinstance(raw_sources, list):
            raise ValueError("'sources' must be a list.")

        loaded_sources = []
        seen_ids = set()

        for raw_source in raw_sources:

            if not isinstance(raw_source, dict):
                raise ValueError("Every source must be a mapping.")

            source = SourceConfig(**raw_source).validate()

            if source.id in seen_ids:

                raise ValueError(
                    f"Duplicate source ID: {source.id}"
                )

            seen_ids.add(source.id)
            loaded_sources.append(source)

        self.sources = loaded_sources

        return list(self.sources)

    def get_all(self):

        return list(self.sources)

    def get_enabled(self):

        return [
            source
            for source in self.sources
            if source.enabled
        ]

    def get_authorized(self):

        return [
            source
            for source in self.sources
            if source.enabled and source.reuse_authorized
        ]

    def get_source(self, source_id):

        for source in self.sources:

            if source.id == source_id:
                return source

        return None

    def summary(self):

        return {
            "total_sources": len(self.sources),
            "enabled_sources": len(self.get_enabled()),
            "disabled_sources": (
                len(self.sources) - len(self.get_enabled())
            ),
            "authorized_sources": len(self.get_authorized()),
        }
