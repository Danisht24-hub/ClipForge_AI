import re
from collections import Counter

import numpy as np


class ContentAnalyzer:

    STOP_WORDS = set("""
        a an the is am are was were be been being
        i me my mine you your yours he she it its
        we our they their them this that these those
        and or but if of in on at to for from with
        as by so do does did have has had can could
        would should will shall may might must
        very just really there here then than
        what which who whom when where how
        है हैं था थी थे का की के को में से पर ने और या
        यह वह ये वो मैं तुम हम आप इस उस एक ही भी तो हो कर किया करना
        hai hain tha thi the ka ki ke ko me se par ne aur ya ye wo ek hi bhi toh
    """.split())

    FILLER_WORDS = {
        "um", "uh", "umm", "ah",
        "bro", "like", "okay",
        "yeah", "hmm", "basically",
        "actually", "literally", "honestly",
        "मतलब", "अरे", "यार", "हम्म", "बस"
    }

    HOOK_PATTERNS = [

        # Curiosity
        r"\bwhat if\b",
        r"\bdid you know\b",
        r"\bimagine\b",
        r"\bthe truth is\b",
        r"\bhere is why\b",
        r"\bhere's why\b",
        r"\bnever\b",
        r"\bsecret\b",
        r"\bwatch this\b",
        r"\blisten\b",

        # Strong opinions
        r"\bthe biggest mistake\b",
        r"\bthe problem is\b",
        r"\bmost people\b",
        r"\bnobody\b",
        r"\beveryone\b",
        r"\bstop doing\b",
        r"\bi believe\b",
        r"\bi realized\b",

        # Storytelling
        r"\bone day\b",
        r"\bi remember\b",
        r"\bwhat happened\b",
        r"\blet me tell you\b",
        r"\bthe first time\b",
        r"\bi lost\b",
        r"\bi won\b",

        # Reactions
        r"\bno way\b",
        r"\boh my god\b",
        r"\bi can't believe\b",
        r"\bwe did it\b",
        r"\bwait\b",

        # Educational
        r"\bthe reason\b",
        r"\bthe key\b",
        r"\bhow to\b",
        r"\bwhat happens\b",
        r"\bwhy\b",

        # Hindi / Hinglish hooks
        r"\bkya\b",
        r"\bkyu\b",
        r"\bkyunki\b",
        r"\bsach\b",
        r"\basli\b",
        r"(?:क्या|क्यों|कैसे|सच|असली|राज़|गलती|यकीन|देखो|सुनो|सोचो|अगर)"
    ]

    EMOTIONAL_WORDS = {
        "love", "hate", "afraid",
        "fear", "happy", "sad",
        "pain", "hope", "dream",
        "crazy", "insane", "amazing",
        "incredible", "impossible",
        "shocking", "terrible",
        "beautiful", "special",
        "finally", "unbelievable",
        "success", "failure",
        "proud", "excited",
        "surprised", "worried",
        "secret", "truth", "mistake",
        "warning", "dangerous", "genius",
        "legend", "million", "billion",
        "crore", "lakh",
        "प्यार", "नफरत", "डर", "सपना", "पागल",
        "खतरनाक", "कमाल", "जबरदस्त", "असली", "धोखा",
        "जीत", "हार", "करोड़", "लाख"
    }

    NARRATIVE_CONNECTORS = {
        "because", "therefore",
        "however", "although",
        "but", "then", "finally",
        "instead", "until",
        "after", "before",
        "eventually", "actually",
        "suddenly", "consequently",
        "kyunki", "lekin", "phir", "isliye",
        "क्योंकि", "लेकिन", "फिर", "तब", "इसलिए", "आखिरकार", "असल"
    }

    @staticmethod
    def tokenize(text):

        text = re.sub(
            r"(?<=\w)\s+'\s*(?=\w)",
            "'",
            text.lower()
        )

        return re.findall(
            r"[a-z]+(?:'[a-z]+)?|[\u0900-\u097F]+|\d+",
            text
        )

    # ----------------------------------
    # Opening hook strength
    # ----------------------------------

    def hook_score(self, text):

        words = text.split()

        opening = " ".join(
            words[:20]
        ).lower()

        score = 0.0

        for pattern in self.HOOK_PATTERNS:

            if re.search(pattern, opening):

                score += 0.35

        if "?" in opening:
            score += 0.20

        if "!" in opening:
            score += 0.10

        if re.search(r"\b\d+\b", opening):
            score += 0.15

        if words and words[0].lower().strip(".,!?;:-।") in self.FILLER_WORDS and score < 0.25:
            score = max(0.0, score - 0.10)

        return min(score, 1.0)

    # ----------------------------------
    # Information density
    # ----------------------------------

    def information_score(self, text):

        tokens = self.tokenize(text)

        if not tokens:
            return 0.0

        content_words = [
            word for word in tokens
            if word not in self.STOP_WORDS
            and word not in self.FILLER_WORDS
        ]

        if not content_words:
            return 0.0

        lexical_density = (
            len(content_words) / len(tokens)
        )

        diversity = (
            len(set(content_words))
            / len(content_words)
        )

        score = (
            0.55 * lexical_density
            + 0.45 * diversity
        )

        return float(
            np.clip(score, 0, 1)
        )

    # ----------------------------------
    # Narrative structure
    # ----------------------------------

    def narrative_score(self, text):

        tokens = self.tokenize(text)

        if not tokens:
            return 0.0

        connector_count = sum(
            word in self.NARRATIVE_CONNECTORS
            for word in tokens
        )

        connector_score = min(
            connector_count / 4,
            1.0
        )

        sentences = [
            sentence.strip()
            for sentence in re.split(
                r"[.!?।]+", text
            )
            if sentence.strip()
        ]

        sentence_score = min(
            len(sentences) / 4,
            1.0
        )

        ending_score = (
            1.0
            if text.strip().endswith(
                (".", "!", "?", "।")
            )
            else 0.0
        )

        return (
            0.40 * connector_score
            + 0.30 * sentence_score
            + 0.30 * ending_score
        )

    # ----------------------------------
    # Emotional significance
    # ----------------------------------

    def emotion_score(self, text):

        tokens = self.tokenize(text)

        if not tokens:
            return 0.0

        emotional_words = {
            word
            for word in tokens
            if word in self.EMOTIONAL_WORDS
        }

        unique_emotions = len(
            emotional_words
        )

        punctuation = min(
            text.count("!") / 4,
            1.0
        )

        lexical_score = min(
            unique_emotions / 3,
            1.0
        )

        return (
            0.80 * lexical_score
            + 0.20 * punctuation
        )

    # ----------------------------------
    # Excessive repetition
    # ----------------------------------

    def repetition_score(self, text):

        tokens = self.tokenize(text)

        if len(tokens) < 4:
            return 0.0

        filler_ratio = sum(
            token in self.FILLER_WORDS
            for token in tokens
        ) / len(tokens)

        trigrams = [
            tuple(tokens[i:i + 3])
            for i in range(len(tokens) - 2)
        ]

        counts = Counter(trigrams)

        repeated = sum(
            count - 1
            for count in counts.values()
            if count > 1
        )

        phrase_repetition = (
            repeated / max(len(trigrams), 1)
        )

        penalty = (
            0.35 * filler_ratio
            + 0.65 * phrase_repetition
        )

        return float(
            np.clip(penalty, 0, 1)
        )

    # ----------------------------------
    # Similarity between two clips
    # ----------------------------------

    def text_similarity(self, first, second):

        def shingles(text):

            tokens = [
                token
                for token in self.tokenize(text)
                if token not in self.FILLER_WORDS
            ]

            return {
                tuple(tokens[i:i + 3])
                for i in range(len(tokens) - 2)
            }

        first_set = shingles(first)
        second_set = shingles(second)

        if not first_set or not second_set:
            return 0.0

        return (
            len(first_set & second_set)
            / len(first_set | second_set)
        )

    # ----------------------------------
    # Complete content analysis
    # ----------------------------------

    def analyse(self, text):

        return {

            "hook_strength":
                self.hook_score(text),

            "information_density":
                self.information_score(text),

            "narrative_structure":
                self.narrative_score(text),

            "emotional_significance":
                self.emotion_score(text),

            "repetition_penalty":
                self.repetition_score(text)
        }