import json
import re
from pathlib import Path


class MetadataGenerator:

    def __init__(self, config):

        self.config = config

        self.max_title_length = config.get(
            "max_title_length", 90
        )

        self.max_description_length = config.get(
            "max_description_length", 1000
        )

        self.max_hashtags = config.get(
            "max_hashtags", 5
        )

    @staticmethod
    def clean_text(text):

        text = re.sub(
            r"(?<=\w)\s+'\s*(?=\w)",
            "'",
            text
        )

        text = re.sub(
            r"\s+([,.!?;:])",
            r"\1",
            text
        )

        text = re.sub(r"\s+", " ", text)

        return text.strip()

    @staticmethod
    def truncate(text, limit):

        if len(text) <= limit:
            return text

        shortened = text[:limit - 3]

        if " " in shortened:
            shortened = shortened.rsplit(" ", 1)[0]

        return shortened.rstrip() + "..."

    @staticmethod
    def format_timestamp(seconds):

        seconds = max(0, int(seconds))

        hours, remaining = divmod(seconds, 3600)
        minutes, seconds = divmod(remaining, 60)

        return f"{hours:02}:{minutes:02}:{seconds:02}"

    # -----------------------------------
    # Generate title
    # -----------------------------------

    def generate_title(self, transcript):

        transcript = self.clean_text(transcript)

        sentences = re.split(
            r"(?<=[.!?])\s+",
            transcript
        )

        candidates = [
            sentence.strip()
            for sentence in sentences
            if 5 <= len(sentence.split()) <= 18
        ]

        if not candidates:

            title = " ".join(
                transcript.split()[:12]
            )

        else:

            def sentence_score(sentence):

                score = 0

                if "?" in sentence:
                    score += 2

                if "!" in sentence:
                    score += 1.5

                if re.search(r"\b\d+\b", sentence):
                    score += 2

                if re.search(r"\b(never|secret|crazy|insane|truth|mistake|why|how|shocked|reacted|won|lost|million|first|best|worst)\b", sentence, re.I):
                    score += 1.5

                if re.match(r"^(so|and|but|because|well|like|there was|it was|you know)\b", sentence.strip(), re.I):
                    score -= 1.5

                score += min(
                    len(set(sentence.lower().split())),
                    12
                ) / 12

                return score

            title = max(
                candidates,
                key=sentence_score
            )

        title = re.sub(r"^(so|and|well|like),?\s+", "", title.strip(" .,;"), flags=re.I)

        if not title:
            title = "Video Highlight"

        title = title[0].upper() + title[1:]

        return self.truncate(
            title,
            self.max_title_length
        )

    # -----------------------------------
    # Generate hashtags
    # -----------------------------------

    def generate_hashtags(self, category):

        hashtags = list(
            self.config.get(
                "default_hashtags",
                ["#Shorts"]
            )
        )

        categories = self.config.get(
            "categories", {}
        )

        hashtags.extend(
            categories.get(category, [])
        )

        hashtags = list(
            dict.fromkeys(hashtags)
        )

        return hashtags[:self.max_hashtags]

    # -----------------------------------
    # Generate description
    # -----------------------------------

    def generate_description(
        self,
        transcript,
        start,
        end,
        hashtags,
        source_credit=None
    ):

        transcript = self.clean_text(transcript)

        excerpt = self.truncate(
            transcript,
            350
        )

        sections = [excerpt]

        if source_credit:

            sections.append(
                f"Source: {source_credit}"
            )

        if self.config.get(
            "include_source_timestamps", True
        ):

            sections.append(
                "Original segment: "
                + self.format_timestamp(start)
                + " - "
                + self.format_timestamp(end)
            )

        sections.append(
            " ".join(hashtags)
        )

        description = "\n\n".join(sections)

        return self.truncate(
            description,
            self.max_description_length
        )

    # -----------------------------------
    # Generate individual clip metadata
    # -----------------------------------

    def generate(
        self,
        clip,
        highlight,
        category="general",
        source_credit=None
    ):

        transcript = self.clean_text(
            highlight.get("transcript", "")
        )

        title = self.generate_title(transcript)

        hashtags = self.generate_hashtags(
            category
        )

        description = self.generate_description(
            transcript,
            clip["start"],
            clip["end"],
            hashtags,
            source_credit
        )

        return {

            "clip_id": Path(clip["video"]).stem,

            "video_path": clip["video"],

            "rank": clip["rank"],

            "title": title,

            "description": description,

            "hashtags": hashtags,

            "category": category,

            "start": clip["start"],

            "end": clip["end"],

            "duration": clip["duration"],

            "highlight_score": clip["score"],

            "transcript": transcript,

            "source_credit": source_credit,

            "publishing_status": self.config.get(
                "publishing_status",
                "pending_review"
            ),

            "youtube_video_id": None,

            "youtube_url": None,

            "published_at": None
        }

    # -----------------------------------
    # Generate batch metadata
    # -----------------------------------

    def generate_all(
        self,
        clips,
        highlights,
        category="general",
        source_credit=None
    ):

        highlight_map = {
            item["rank"]: item
            for item in highlights
        }

        results = []

        for clip in clips:

            highlight = highlight_map.get(
                clip["rank"]
            )

            if highlight is None:
                continue

            metadata = self.generate(
                clip,
                highlight,
                category,
                source_credit
            )

            results.append(metadata)

        return results

    # -----------------------------------
    # Save metadata
    # -----------------------------------

    @staticmethod
    def save(metadata, output_path):

        output_path = Path(output_path)

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        output_path.write_text(
            json.dumps(
                metadata,
                indent=4,
                ensure_ascii=False
            ),
            encoding="utf-8"
        )

        print(
            f"[SUCCESS] Metadata saved: {output_path}"
        )