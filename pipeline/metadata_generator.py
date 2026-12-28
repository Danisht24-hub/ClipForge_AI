from collections import Counter
import json
import re
from pathlib import Path


_STOP_SEARCH_WORDS = {
    "a", "an", "the", "is", "am", "are", "was", "were", "be", "been", "being",
    "i", "me", "my", "you", "your", "he", "she", "it", "its", "we", "our", "they",
    "their", "them", "this", "that", "these", "those", "and", "or", "but", "if",
    "of", "in", "on", "at", "to", "for", "from", "with", "as", "by", "so", "do",
    "does", "did", "have", "has", "had", "can", "could", "would", "should", "will",
    "just", "really", "there", "here", "then", "than", "what", "which", "who",
    "when", "where", "how", "why", "like", "know", "going", "got", "get", "one",
    "two", "thing", "things", "something", "someone", "everyone", "people", "very",
    "also", "much", "many", "more", "some", "about", "after", "before", "because",
    "fuck", "fucking", "shit", "bitch", "nigga", "nigger", "asshole",
    "hai", "hain", "tha", "thi", "the", "ka", "ki", "ke", "ko", "me", "se", "par",
    "ne", "aur", "ye", "wo", "kya", "toh", "bhi", "ek", "kar", "kiya", "hua",
    "है", "हैं", "था", "थी", "थे", "का", "की", "के", "को", "में", "से", "पर",
    "ने", "और", "या", "यह", "वह", "ये", "वो", "मैं", "तुम", "हम", "आप", "एक",
    "ही", "भी", "तो", "हो", "कर", "किया", "करना", "क्या", "कैसे", "मतलब",
}


class MetadataGenerator:

    def __init__(self, config):

        self.config = config

        self.max_title_length = config.get(
            "max_title_length", 90
        )

        self.max_description_length = config.get(
            "max_description_length", 1500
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

    @staticmethod
    def clean_source_topic(source_title):

        text = re.sub(r"\s+", " ", str(source_title or "")).strip(" -|")
        text = re.sub(
            r"\s*[|–—]\s*(full (stream|episode|podcast|video)|live stream|official video|episode\s*#?\d*).*$",
            "",
            text,
            flags=re.I,
        )
        text = re.sub(r"\[[^\]]*\]|\([^)]*(full|stream|official|4k|hd)[^)]*\)", "", text, flags=re.I)
        text = re.sub(r"\s*#\w+", "", text)
        return re.sub(r"\s+", " ", text).strip(" -|:,")

    @classmethod
    def extract_search_keywords(
        cls,
        source_title,
        transcript="",
        category="general",
        source_credit=None,
        max_keywords=22,
    ):
        """Extract real YouTube search terms, entities, and bigrams from clip context."""
        clean_src = cls.clean_source_topic(source_title)
        raw_transcript = re.sub(r"https?://\S+|#\w+", " ", str(transcript or ""))
        scored = Counter()
        display_form = {}

        def _register(term, weight):
            key = term.lower().strip()
            if len(key) < 3 or len(key) > 48:
                return
            if key in _STOP_SEARCH_WORDS:
                return
            if any(part in _STOP_SEARCH_WORDS for part in key.split()[:1]) and " " in key:
                return
            if key.isdigit():
                return
            scored[key] += weight
            if key not in display_form or (any(c.isupper() for c in term) and not any(c.isupper() for c in display_form[key])):
                display_form[key] = term

        def _scan(text, base_weight):
            tokens = re.findall(r"[A-Za-z][A-Za-z0-9']*|[\u0900-\u097F]+", str(text or ""))
            filtered = []
            for tok in tokens:
                low = tok.lower()
                if len(low) < 3 or low in _STOP_SEARCH_WORDS:
                    filtered.append(None)
                    continue
                cap_boost = 2.0 if (tok[0].isupper() and not tok.isupper()) else 1.0
                _register(tok, base_weight * cap_boost)
                filtered.append(tok)
            for a, b in zip(filtered, filtered[1:]):
                if a and b:
                    both_cap = 1.8 if (a[0].isupper() and b[0].isupper()) else 1.0
                    _register(f"{a} {b}", base_weight * 1.15 * both_cap)

        if clean_src:
            _scan(clean_src, 4.0)
        if source_credit and not str(source_credit).startswith("http"):
            _register(str(source_credit).strip(), 3.0)
        _scan(raw_transcript, 1.0)

        category_queries = {
            "gaming": ["gaming shorts", "gameplay highlights", "gaming clips"],
            "podcast": ["podcast clips", "podcast shorts", "interview clips"],
            "sports": ["sports highlights", "sports shorts"],
            "irl": ["irl clips", "irl moments", "viral clips"],
            "comedy": ["funny shorts", "comedy clips"],
            "educational": ["interesting facts", "explained", "educational shorts"],
            "reaction": ["reaction clips", "reaction shorts"],
            "motivation": ["motivation shorts", "mindset"],
            "general": ["viral shorts", "trending shorts"],
        }

        ordered = [display_form[k] for k, _ in scored.most_common(max_keywords)]
        seen = {k.lower() for k in ordered}

        def _append_unique(phrase):
            low = phrase.lower().strip()
            if low and low not in seen:
                seen.add(low)
                ordered.append(phrase.strip())

        combined_text = f"{clean_src} {raw_transcript}"
        if re.search(r"[\u0900-\u097F]", combined_text):
            _append_unique("hindi shorts")
            if category == "podcast":
                _append_unique("hindi podcast")

        for tag in category_queries.get(category or "general", []):
            _append_unique(tag)
        _append_unique("shorts")
        _append_unique("youtube shorts")
        return ordered[:max_keywords]

    @staticmethod
    def extract_topic_hashtags(keywords, category="general", limit=5):
        """Convert top clean keywords into clickable #TopicHashtags without spam."""
        out = ["#Shorts"]
        seen = {"#shorts"}
        cat_tag = {
            "gaming": "#Gaming",
            "podcast": "#PodcastClips",
            "sports": "#Sports",
            "irl": "#IRL",
            "comedy": "#Comedy",
            "educational": "#Facts",
            "reaction": "#Reaction",
            "motivation": "#Motivation",
        }.get(category)
        if cat_tag and cat_tag.lower() not in seen:
            seen.add(cat_tag.lower())
            out.append(cat_tag)
        for kw in keywords or ():
            low = kw.lower()
            if low in {"shorts", "youtube shorts", "viral shorts", "trending shorts"}:
                continue
            parts = re.findall(r"[A-Za-z0-9]+|[\u0900-\u097F]+", kw)
            if not parts or len(parts) > 2:
                continue
            if any(p.lower() in _STOP_SEARCH_WORDS for p in parts):
                continue
            formatted = "".join(p if re.search(r"[\u0900-\u097F]", p) else (p[0].upper() + p[1:]) for p in parts)
            if len(formatted) < 3 or len(formatted) > 26:
                continue
            tag = "#" + formatted
            if tag.lower() not in seen:
                seen.add(tag.lower())
                out.append(tag)
            if len(out) >= limit:
                break
        return out[:limit]

    # -----------------------------------
    # Generate title
    # -----------------------------------

    def generate_title(self, transcript):

        transcript = self.clean_text(transcript)

        sentences = re.split(
            r"(?<=[.!?।])\s+",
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
        source_credit=None,
        source_title=None,
        search_keywords=None,
    ):

        transcript = self.clean_text(transcript)

        excerpt = self.truncate(
            transcript,
            380
        )

        sections = [excerpt] if excerpt else []

        clean_topic = self.clean_source_topic(source_title) if source_title else ""
        if clean_topic and clean_topic.lower() not in excerpt.lower():
            sections.append(f"Featured topic: {clean_topic}")

        if search_keywords:
            topic_terms = [
                k for k in search_keywords
                if k.lower() not in {"shorts", "youtube shorts", "viral shorts", "trending shorts"}
            ][:6]
            if topic_terms:
                sections.append("Topics: " + ", ".join(topic_terms))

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

        search_tags = self.extract_search_keywords(
            title,
            transcript,
            category=category,
            source_credit=source_credit,
        )

        hashtags = list(
            dict.fromkeys(
                [
                    *self.generate_hashtags(category),
                    *self.extract_topic_hashtags(search_tags, category=category, limit=self.max_hashtags),
                ]
            )
        )[:self.max_hashtags]

        description = self.generate_description(
            transcript,
            clip["start"],
            clip["end"],
            hashtags,
            source_credit,
            search_keywords=search_tags,
        )

        return {

            "clip_id": Path(clip["video"]).stem,

            "video_path": clip["video"],

            "rank": clip["rank"],

            "title": title,

            "description": description,

            "hashtags": hashtags,

            "search_tags": search_tags,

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