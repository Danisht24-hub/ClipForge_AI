from pathlib import Path
import json
import os
import re
import shutil
import subprocess

_POWER_WORD_RE = re.compile(
    r"^(?:\d+[%$₹kmbKMB]?|never|always|secret|truth|crazy|insane|impossible|"
    r"shocked|mistake|warning|million|billion|crore|lakh|win|won|lost|best|worst|"
    r"first|only|stop|watch|wait|सच|असली|गलती|करोड़|लाख|राज़|कमाल)$",
    re.IGNORECASE,
)

_FONT_CACHE = None


def resolve_subtitle_font(font_name):
    """Preserve Windows/explicit fonts; select an installed sans font on POSIX when Arial is absent."""
    global _FONT_CACHE
    if os.name == 'nt' or not font_name or font_name != 'Arial':
        return font_name
    if _FONT_CACHE is None:
        fc = shutil.which('fc-list')
        installed = set()
        if fc:
            try:
                out = subprocess.check_output([fc, ':', 'family'], text=True, timeout=5)
                installed = {part.strip().lower() for line in out.splitlines() for part in line.split(',') if part.strip()}
            except (OSError, subprocess.SubprocessError):
                installed = set()
        if 'arial' in installed:
            _FONT_CACHE = 'Arial'
        else:
            for candidate in ('Liberation Sans', 'DejaVu Sans', 'Noto Sans', 'Ubuntu', 'FreeSans'):
                if candidate.lower() in installed:
                    _FONT_CACHE = candidate
                    break
            else:
                _FONT_CACHE = 'DejaVu Sans'
    return _FONT_CACHE


def ass_timestamp(seconds):
    centiseconds = max(0, round(seconds * 100))

    hours, centiseconds = divmod(
        centiseconds, 360000
    )

    minutes, centiseconds = divmod(
        centiseconds, 6000
    )

    seconds, centiseconds = divmod(
        centiseconds, 100
    )

    return (
        f"{hours}:{minutes:02}:"
        f"{seconds:02}.{centiseconds:02}"
    )


def srt_timestamp(seconds):
    milliseconds = max(0, round(seconds * 1000))

    hours, milliseconds = divmod(
        milliseconds, 3600000
    )

    minutes, milliseconds = divmod(
        milliseconds, 60000
    )

    seconds, milliseconds = divmod(
        milliseconds, 1000
    )

    return (
        f"{hours:02}:{minutes:02}:"
        f"{seconds:02},{milliseconds:03}"
    )


class SubtitleGenerator:

    def __init__(self, config):

        self.config = config

        self.max_words = config.get(
            "max_words", 3
        )

        self.max_gap = config.get(
            "max_gap", 0.6
        )

        self.max_characters = config.get(
            "max_characters", 22
        )

    @staticmethod
    def load_transcript(path):

        with open(
            path,
            "r",
            encoding="utf-8"
        ) as file:

            return json.load(file)

    @staticmethod
    def flatten_words(transcript):

        words = []

        for segment in transcript.get("segments", []):

            raw_words = [
                word for word in segment.get("words", [])
                if str(word.get("word", "")).strip() and float(word.get("end", 0)) > float(word.get("start", 0))
            ]
            if raw_words:
                words.extend(raw_words)
            else:
                text = str(segment.get("text") or "").strip()
                try:
                    s_start = float(segment["start"])
                    s_end = float(segment["end"])
                except (KeyError, TypeError, ValueError):
                    continue
                tokens = [t for t in text.split() if t.strip()]
                if tokens and s_end > s_start:
                    step = (s_end - s_start) / len(tokens)
                    for i, tok in enumerate(tokens):
                        words.append({
                            "word": tok,
                            "start": round(s_start + i * step, 3),
                            "end": round(s_start + (i + 1) * step, 3),
                        })

        return sorted(
            words,
            key=lambda word: word["start"]
        )

    def group_words(self, words):

        groups = []
        current = []

        for word in words:

            if current:

                gap = (
                    word["start"]
                    - current[-1]["end"]
                )

                candidate = " ".join(
                    w["word"]
                    for w in current + [word]
                )

                if (
                    len(current) >= self.max_words
                    or gap > self.max_gap
                    or len(candidate) > self.max_characters
                ):

                    groups.append(current)
                    current = []

            current.append(word)

            if word["word"].endswith(
                (".", "!", "?", "।")
            ):

                groups.append(current)
                current = []

        if current:
            groups.append(current)

        return groups

    def format_word(self, text):

        if self.config.get("uppercase", True):
            text = text.upper()

        return (
            text.replace("\\", "")
                .replace("{", "(")
                .replace("}", ")")
        )

    def generate_ass(
        self,
        transcript,
        output_path,
        start_time=0,
        end_time=None
    ):

        output_path = Path(output_path)

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        words = self.flatten_words(transcript)

        if end_time is None:
            end_time = transcript["duration"]

        words = [
            {
                **word,
                "start": max(
                    0,
                    word["start"] - start_time
                ),
                "end": min(
                    end_time,
                    word["end"]
                ) - start_time
            }
            for word in words
            if (
                word["end"] > start_time
                and word["start"] < end_time
            )
        ]

        groups = self.group_words(words)

        font = resolve_subtitle_font(
            self.config.get("font", "Arial")
        )

        font_size = self.config.get(
            "font_size", 84
        )

        primary = self.config.get(
            "primary_color", "&H00FFFFFF"
        )

        highlight = self.config.get(
            "highlight_color", "&H0000FFFF"
        )

        outline = self.config.get(
            "outline_color", "&H00000000"
        )

        outline_width = self.config.get(
            "outline_width", 6
        )

        shadow = self.config.get(
            "shadow", 2
        )

        x = self.config.get(
            "position_x", 540
        )

        y = self.config.get(
            "position_y", 960
        )

        bold = -1 if self.config.get(
            "bold", True
        ) else 0

        header = f"""[Script Info]
Title: ClipForge AI Animated Captions
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
ScaledBorderAndShadow: yes
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},{font_size},{primary},{highlight},{outline},&H80000000,{bold},0,0,0,100,100,0,0,1,{outline_width},{shadow},5,70,70,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

        events = []

        sound_profile = str(self.config.get("sound_profile") or "").strip().lower()
        edit_style = str(self.config.get("edit_style") or "").strip().lower()
        if not edit_style:
            edit_style = (
                "podcast" if sound_profile == "phonk"
                else "mystery" if sound_profile == "mystery"
                else "comedy" if sound_profile == "comedy"
                else "default"
            )
        channel_handle = str(self.config.get("channel_handle") or "").strip()

        theme_bar = {
            "podcast": "&H002626FF&",
            "mystery": "&H00FFFF55&",
            "comedy": "&H0000FFFF&",
            "sports": "&H0055FF7F&",
        }
        bar_color = theme_bar.get(edit_style, "&H0000FFFF&")
        theme_accent = {
            "podcast": "&H002626FF",
            "mystery": "&H00FFFF55",
            "comedy": "&H0000FFFF",
            "sports": "&H0055FF7F",
        }
        accent_power = self.config.get("emphasis_color", theme_accent.get(edit_style, "&H0055FF7F"))
        if edit_style in theme_accent and "emphasis_color" not in self.config:
            highlight = theme_accent[edit_style]

        # Genre-tailored opening hook typography
        hook_line = str(self.config.get("hook_banner") or "").strip()
        if not hook_line and words:
            fillers = {"so", "and", "well", "alright", "okay", "ok", "um", "uh", "like", "yeah", "hey", "guys", "basically", "मतलब", "अरे", "तो", "हम्म"}
            opening = [self.format_word(w["word"]).strip() for w in words[:12] if self.format_word(w["word"]).strip()]
            while opening and opening[0].lower().strip(" .,!?;:-।") in fillers:
                opening.pop(0)
            hook_line = " ".join(opening[:6]).strip(" .,;:-।")
        if len(hook_line) >= 6:
            if len(hook_line) > 38:
                hook_line = (hook_line[:35].rsplit(" ", 1)[0] or hook_line[:35]) + "..."
            hook_line = self.format_word(hook_line) if self.config.get("hook_banner") else hook_line.replace("{", "").replace("}", "")
            if edit_style == "podcast":
                # Dark cinema split two-tone hero opener (white setup + giant crimson word)
                h_parts = hook_line.split()
                top_part = " ".join(h_parts[:-1]) if len(h_parts) > 1 else ""
                hero_word = h_parts[-1] if h_parts else hook_line
                if top_part:
                    events.append(
                        f"Dialogue: 2,0:00:00.00,0:00:02.40,Default,,0,0,0,,{{\\an8\\pos(540,260)\\fs52\\b1\\c&H00FFFFFF&\\3c&H00000000&\\bord4\\shad1\\fad(0,220)}}{top_part}"
                    )
                    events.append(
                        f"Dialogue: 2,0:00:00.00,0:00:02.40,Default,,0,0,0,,{{\\an5\\pos(540,385)\\fs108\\b1\\c{bar_color}\\3c&H00000000&\\bord5\\shad2\\fscx85\\fscy85\\t(0,110,\\fscx108\\fscy108)\\t(110,220,\\fscx100\\fscy100)\\fad(0,220)}}{hero_word}"
                    )
                else:
                    events.append(
                        f"Dialogue: 2,0:00:00.00,0:00:02.40,Default,,0,0,0,,{{\\an8\\pos(540,260)\\fs84\\b1\\c{bar_color}\\3c&H00000000&\\bord5\\shad2}}{hero_word}"
                    )
            elif edit_style == "mystery":
                # Casefile surveillance banner: top-left REC indicator + icy cyan headline + scanner hairline
                events.append(
                    f"Dialogue: 2,0:00:00.00,0:00:02.70,Default,,0,0,0,,{{\\an7\\pos(92,168)\\fs26\\b1\\c&H002626FF&\\3c&H00000000&\\bord3\\shad0\\fad(0,240)}}[ REC ]"
                )
                events.append(
                    f"Dialogue: 1,0:00:00.00,0:00:02.70,Default,,0,0,0,,{{\\an8\\pos(540,236)\\p1\\1c&HBB040A12&\\3c&H00FFFF55&\\bord2\\shad0\\fad(0,240)}}m 0 0 l 940 0 l 940 94 l 0 94{{\\p0}}"
                )
                events.append(
                    f"Dialogue: 2,0:00:00.00,0:00:02.70,Default,,0,0,0,,{{\\an8\\pos(540,256)\\fs50\\b1\\c&H00FFFF55&\\3c&H00000000&\\bord4\\shad2\\fad(0,240)}}{hook_line}"
                )
            elif edit_style == "comedy":
                # Bouncy comic reaction card with bold gold border
                events.append(
                    f"Dialogue: 1,0:00:00.00,0:00:02.50,Default,,0,0,0,,{{\\an8\\pos(540,232)\\p1\\1c&HCC141414&\\3c&H0000FFFF&\\bord4\\shad0\\fscx78\\fscy78\\t(0,110,\\fscx106\\fscy106)\\t(110,210,\\fscx100\\fscy100)\\fad(0,220)}}m 0 0 l 920 0 l 920 96 l 0 96{{\\p0}}"
                )
                events.append(
                    f"Dialogue: 2,0:00:00.00,0:00:02.50,Default,,0,0,0,,{{\\an8\\pos(540,252)\\fs56\\b1\\c&H0000FFFF&\\3c&H00000000&\\bord6\\shad2\\fscx78\\fscy78\\t(0,110,\\fscx106\\fscy106)\\t(110,210,\\fscx100\\fscy100)\\fad(0,220)}}{hook_line}"
                )
            else:
                events.append(
                    f"Dialogue: 1,0:00:00.00,0:00:02.60,Default,,0,0,0,,{{\\an8\\pos(540,244)\\p1\\1c&H99000000&\\3c{bar_color}\\bord2\\shad0\\fad(0,250)}}m 0 0 l 900 0 l 900 84 l 0 84{{\\p0}}"
                )
                events.append(
                    f"Dialogue: 2,0:00:00.00,0:00:02.60,Default,,0,0,0,,{{\\an8\\pos(540,260)\\fs54\\b1\\c{bar_color}\\3c&H00000000&\\bord5\\shad2\\fad(0,250)}}{hook_line}"
                )

        clip_dur = float(end_time or transcript.get("duration") or 0) - float(start_time or 0)

        # Subject tracking overlays (drawn ONLY when real face detections exist, sequential non-overlapping slots)
        hud_pts = self.config.get("face_hud_points") or []
        if edit_style in ("podcast", "mystery") and clip_dur >= 4.0 and words and hud_pts:
            # Keep distinct non-overlapping windows spaced >= 3.0s apart
            filtered_pts = []
            for pt in hud_pts:
                pt_t = max(0.95, float(pt.get('t', 1.2)))
                if not filtered_pts or (pt_t - filtered_pts[-1][0] >= 3.0):
                    filtered_pts.append((pt_t, pt))
                if len(filtered_pts) >= 4:
                    break
            for idx, (pt_t, pt) in enumerate(filtered_pts):
                t_a = pt_t
                next_t = filtered_pts[idx + 1][0] if idx + 1 < len(filtered_pts) else clip_dur - 0.4
                t_b = min(clip_dur - 0.4, next_t - 0.05, t_a + 2.2)
                if t_b <= t_a + 0.4:
                    continue
                bw = max(160, min(420, int(round(float(pt.get('w', 0.28)) * 1080))))
                bh = max(160, min(420, int(round(float(pt.get('h', 0.42)) * 608))))
                cx_px = int(round(float(pt.get('cx', 0.5)) * 1080))
                cy_px = int(round(656 + float(pt.get('cy', 0.42)) * 608))
                bx = max(40, min(1040 - bw, cx_px - bw // 2))
                by = max(650, min(1265 - bh, cy_px - bh // 2))
                if edit_style == "podcast":
                    # Hollow 4-stroke perimeter (never fills interior white across libass versions)
                    t_px = 3
                    events.append(
                        f"Dialogue: 2,{ass_timestamp(t_a)},{ass_timestamp(t_b)},Default,,0,0,0,,"
                        f"{{\\an7\\pos({bx},{by})\\p1\\1c&H002626FF&\\bord0\\shad0}}"
                        f"m 0 0 l {bw} 0 l {bw} {t_px} l 0 {t_px} "
                        f"m 0 {bh-t_px} l {bw} {bh-t_px} l {bw} {bh} l 0 {bh} "
                        f"m 0 0 l {t_px} 0 l {t_px} {bh} l 0 {bh} "
                        f"m {bw-t_px} 0 l {bw} 0 l {bw} {bh} l {bw-t_px} {bh}{{\\p0}}"
                    )
                    events.append(
                        f"Dialogue: 2,{ass_timestamp(t_a)},{ass_timestamp(t_b)},Default,,0,0,0,,"
                        f"{{\\an7\\pos({bx},{max(624, by - 28)})\\fs22\\b0\\c&H00FFFFFF&\\3c&H00000000&\\bord2\\shad0}}x: {cx_px}   y: {cy_px}"
                    )
                    if idx == 0:
                        events.append(
                            f"Dialogue: 2,{ass_timestamp(t_a)},{ass_timestamp(t_b)},Default,,0,0,0,,"
                            f"{{\\an7\\pos(80,646)\\p1\\1c&H88FFFFFF&\\bord0\\shad0}}m 0 0 l 920 0 l 920 2 l 0 2{{\\p0}}"
                        )
                else:
                    # 4-corner L-brackets for surveillance/casefile look
                    arm = max(28, min(52, bw // 5))
                    events.append(
                        f"Dialogue: 2,{ass_timestamp(t_a)},{ass_timestamp(t_b)},Default,,0,0,0,,"
                        f"{{\\an7\\pos({bx},{by})\\p1\\1c&H00FFFF55&\\bord0\\shad0}}"
                        f"m 0 0 l {arm} 0 l {arm} 4 l 4 4 l 4 {arm} l 0 {arm} "
                        f"m {bw-arm} 0 l {bw} 0 l {bw} {arm} l {bw-4} {arm} l {bw-4} 4 l {bw-arm} 4 "
                        f"m 0 {bh-arm} l 4 {bh-arm} l 4 {bh-4} l {arm} {bh-4} l {arm} {bh} l 0 {bh} "
                        f"m {bw-4} {bh-arm} l {bw} {bh-arm} l {bw} {bh} l {bw-arm} {bh} l {bw-arm} {bh-4} l {bw-4} {bh-4}{{\\p0}}"
                    )
                    events.append(
                        f"Dialogue: 2,{ass_timestamp(t_a)},{ass_timestamp(t_b)},Default,,0,0,0,,"
                        f"{{\\an7\\pos({bx},{max(624, by - 28)})\\fs22\\b1\\c&H00FFFF55&\\3c&H00000000&\\bord2\\shad0}}LOC // x:{cx_px} y:{cy_px}"
                    )

        if clip_dur >= 2.0 and words:
            dur_ms = max(1000, int(round(clip_dur * 1000)))
            events.append(
                f"Dialogue: 1,0:00:00.00,{ass_timestamp(clip_dur)},Default,,0,0,0,,"
                f"{{\\an7\\pos(140,1748)\\p1\\1c&H55FFFFFF&\\bord0\\shad0}}m 0 0 l 800 0 l 800 8 l 0 8{{\\p0}}"
            )
            events.append(
                f"Dialogue: 2,0:00:00.00,{ass_timestamp(clip_dur)},Default,,0,0,0,,"
                f"{{\\an7\\pos(140,1748)\\p1\\1c{bar_color}\\bord0\\shad0\\fscx1\\fscy100\\t(0,{dur_ms},\\fscx100)}}m 0 0 l 800 0 l 800 8 l 0 8{{\\p0}}"
            )
        if clip_dur >= 8.0 and words and (clip_dur >= 12.0 or channel_handle):
            cta_start = max(3.0, clip_dur - 2.1)
            cta_map = {
                "podcast": "SAVE & FOLLOW",
                "mystery": "FOLLOW FOR PART 2",
                "comedy": "FOLLOW FOR LAUGHS",
                "sports": "FOLLOW FOR HIGHLIGHTS",
            }
            cta_text = cta_map.get(edit_style, "FOLLOW FOR MORE")
            # Keep ending sign-off clear of bottom-placed smart_crop captions (y > 1450)
            cta_y, handle_y = (240, 304) if int(y) > 1450 else (1624, 1688)
            if channel_handle:
                events.append(
                    f"Dialogue: 2,{ass_timestamp(cta_start)},{ass_timestamp(clip_dur)},Default,,0,0,0,,"
                    f"{{\\an5\\pos(540,{cta_y})\\fs28\\b1\\c&H00FFFFFF&\\3c&H00000000&\\bord4\\shad1\\fad(180,0)}}{cta_text}"
                )
                events.append(
                    f"Dialogue: 3,{ass_timestamp(cta_start)},{ass_timestamp(clip_dur)},Default,,0,0,0,,"
                    f"{{\\an5\\pos(540,{handle_y})\\fs46\\b1\\c{bar_color}\\3c&H00000000&\\bord5\\shad2\\fscx85\\fscy85\\t(0,130,\\fscx106\\fscy106)\\t(130,240,\\fscx100\\fscy100)\\fad(180,0)}}{channel_handle}"
                )
            elif clip_dur >= 12.0:
                solo_y = 260 if int(y) > 1450 else 1675
                events.append(
                    f"Dialogue: 2,{ass_timestamp(cta_start)},{ass_timestamp(clip_dur)},Default,,0,0,0,,"
                    f"{{\\an5\\pos(540,{solo_y})\\fs34\\b1\\c&H00FFFFFF&\\3c&H00000000&\\bord4\\shad1\\fad(180,0)}}{cta_text}"
                )

        power_highlight_enabled = self.config.get("power_word_pop", True)
        callout_enabled = self.config.get("reaction_callouts", True)
        meme_windows = [
            (float(a), float(b))
            for a, b in (self.config.get("meme_windows") or ())
        ]
        last_callout_at = -10.0

        for group in groups:
            if callout_enabled and group:
                g_start = float(group[0]["start"])
                g_text = " ".join(str(w.get("word", "")) for w in group).lower()
                min_cgap = 5.2 if edit_style == "comedy" else 6.5
                if g_start >= 2.8 and g_start - last_callout_at >= min_cgap:
                    callout_label = None
                    callout_color = bar_color
                    if edit_style == "podcast":
                        pm = re.search(
                            r"\b(choose|power|money|truth|secret|never|million|billion|crore|lakh|mindset|win|believe|crazy|insane|wait)\b",
                            g_text,
                        )
                        if pm:
                            callout_label = pm.group(1).upper()
                            callout_color = "&H002626FF&"
                    elif edit_style == "mystery":
                        if re.search(r"\b(secret|truth|clue|evidence|hidden|missing|mystery|nobody|dark)\b|सच|राज़", g_text):
                            callout_label = "THE CLUE"
                            callout_color = "&H00FFFF55&"
                        elif re.search(r"\b(strange|weird|creepy|unexplained|how|why|never)\b|अजीब|कैसे", g_text):
                            callout_label = "UNEXPLAINED"
                            callout_color = "&H0000A5FF&"
                        elif re.search(r"\b(wait|watch|look|hold on)\b|रुको|देखो", g_text):
                            callout_label = "LOOK CLOSELY"
                            callout_color = "&H00FFFF55&"
                    elif edit_style == "comedy":
                        if re.search(r"\b(roasted|burn|destroyed|stupid|dumb|fail|skill issue)\b|गलती|बेकार", g_text):
                            callout_label = "ROASTED!"
                            callout_color = "&H00B469FF&"
                        elif re.search(r"\b(wait|what|no way|bro|seriously|hold on)\b|रुको|क्या|अरे", g_text):
                            callout_label = "WAIT WHAT?!"
                            callout_color = "&H0000FFFF&"
                        elif re.search(r"\b(crazy|insane|win|clutch|goat|laugh|funny|omg)\b|हंसी|कमाल", g_text):
                            callout_label = "GG!!" if "win" in g_text or "clutch" in g_text else "WILD!!"
                            callout_color = "&H0055FF7F&"
                    elif edit_style == "sports":
                        if re.search(r"\b(win|won|goal|clutch|unbelievable|insane|record|first)\b|जीत|कमाल", g_text):
                            callout_label = "CLUTCH!"
                            callout_color = "&H0055FF7F&"
                    if not callout_label and edit_style not in ("podcast",):
                        if re.search(r"\b(wait|what|no way|hold on)\b|रुको|क्या|अरे", g_text):
                            callout_label = "WAIT WHAT?!"
                            callout_color = "&H00FFFF55&"
                        elif re.search(r"\b(crazy|insane|impossible|unbelievable|shocked|omg)\b|पागल|कमाल", g_text):
                            callout_label = "PLOT TWIST" if edit_style == "mystery" else "WILD!!"
                            callout_color = "&H0055FF7F&"
                        elif re.search(r"\b(secret|truth|million|billion|crore|lakh)\b|\d+[%$₹kmbKMB]?|सच|राज़", g_text):
                            callout_label = "CLUE" if edit_style == "mystery" else "KEY FACT"
                            callout_color = "&H0000D7FF&"
                    if callout_label:
                        c_end = min(float(group[-1]["end"]) + 0.40, g_start + 1.05)
                        fs_sz = 114 if edit_style == "podcast" else 82 if edit_style == "mystery" else 68 if edit_style == "comedy" else 56
                        y_pos = 495 if edit_style == "podcast" else 505 if edit_style == "mystery" else 520
                        peak = 118 if edit_style == "comedy" else 110
                        meme_conflict = any(g_start < (mb + 0.25) and c_end > (ma - 0.25) for ma, mb in meme_windows)
                        if c_end > g_start + 0.25 and not meme_conflict:
                            events.append(
                                f"Dialogue: 2,{ass_timestamp(g_start)},{ass_timestamp(c_end)},Default,,0,0,0,,"
                                f"{{\\an5\\pos(540,{y_pos})\\fs{fs_sz}\\b1\\c{callout_color}\\3c&H00000000&\\bord5\\shad2"
                                f"\\fscx74\\fscy74\\t(0,95,\\fscx{peak}\\fscy{peak})\\t(95,190,\\fscx100\\fscy100)\\fad(30,220)}}{callout_label}"
                            )
                            last_callout_at = g_start

            for index, active_word in enumerate(group):

                start = active_word["start"]

                if index + 1 < len(group):

                    end = group[index + 1]["start"]

                else:

                    end = active_word["end"]

                if end <= start:
                    continue

                styled_words = []

                for word_index, word in enumerate(group):

                    raw_token = str(word["word"]).strip(" .,!?;:-।\"'")
                    text = self.format_word(
                        word["word"]
                    )

                    if word_index == index:
                        active_color = (
                            accent_power
                            if power_highlight_enabled and _POWER_WORD_RE.match(raw_token)
                            else highlight
                        )
                        text = (
                            r"{\c"
                            + active_color
                            + r"\fscx110\fscy110}"
                            + text
                            + r"{\c"
                            + primary
                            + r"\fscx100\fscy100}"
                        )

                    styled_words.append(text)

                caption = " ".join(styled_words)

                position = (
                    r"{\an5\pos("
                    + str(x)
                    + ","
                    + str(y)
                    + ")}"
                )

                if (
                    index == 0
                    and self.config.get(
                        "animation", True
                    )
                ):

                    scale = self.config.get(
                        "pop_scale", 110
                    )

                    duration = min(
                        self.config.get(
                            "pop_duration_ms", 100
                        ),
                        max(1, int((end - start) * 1000))
                    )

                    position += (
                        r"{\fscx"
                        + str(scale)
                        + r"\fscy"
                        + str(scale)
                        + r"\t(0,"
                        + str(duration)
                        + r",\fscx100\fscy100)}"
                    )

                event = (
                    "Dialogue: 0,"
                    + ass_timestamp(start)
                    + ","
                    + ass_timestamp(end)
                    + ",Default,,0,0,0,,"
                    + position
                    + caption
                )

                events.append(event)

        output_path.write_text(
            header + "\n".join(events) + "\n",
            encoding="utf-8"
        )

        print(
            f"[SUCCESS] Generated {len(events)} "
            f"animated subtitle events"
        )

        print(f"[SUCCESS] ASS saved: {output_path}")

        return str(output_path)

    def generate_srt(
        self,
        transcript,
        output_path
    ):

        output_path = Path(output_path)

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        words = self.flatten_words(transcript)

        groups = self.group_words(words)

        entries = []

        for index, group in enumerate(
            groups, start=1
        ):

            text = " ".join(
                self.format_word(word["word"])
                for word in group
            )

            entries.append(
                f"{index}\n"
                f"{srt_timestamp(group[0]['start'])}"
                f" --> "
                f"{srt_timestamp(group[-1]['end'])}\n"
                f"{text}\n"
            )

        output_path.write_text(
            "\n".join(entries),
            encoding="utf-8"
        )

        print(
            f"[SUCCESS] SRT saved: {output_path}"
        )

        return str(output_path)
    