"""Local user-supplied meme cutaway catalog and context-aware cue selector.

Processes only local meme video files supplied by the user (for example under
data/memes_user/ or data/creator_assets/<profile>/memes/). Ships with zero
third-party copyrighted media; if no local meme folder exists, returns [].
"""
import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MEME_EXTS = {'.mp4', '.mov', '.webm', '.mkv'}

# Excludes explicit/NSFW titles and long non-reaction countdowns by default.
_EXPLICIT_RE = re.compile(r'\b(orgasm|fuck|f word|mf)\b|\bm\s+f\b', re.I)
_SKIP_RE = re.compile(r'\b(old film countdown|garoto dando joinha)\b', re.I)

# (category, trigger regex, clip filename keywords ordered by fit, max_trim_sec)
_MEME_RULES = [
    (
        'shock_wtf',
        re.compile(r'\b(wait|what|wtf|no way|hold on|stop|seriously|impossible|shocked|scared)\b|रुको|क्या|अरे|असंभव', re.I),
        ('ayo wtf', 'ishowspeed shocked', 'fan jaw drops', 'speed scared', 'blinking white guy', 'what do mean', 'anime zoom', 'daddy chill'),
        2.1,
    ),
    (
        'roast_savage',
        re.compile(r'\b(roasted|burn|destroyed|mistake|stupid|dumb|revenge|karma|payback|lie|exposed|evil|villain)\b|गलती|बेकार|धोखा', re.I),
        ('boom roasted', 'joke wasnt funny', 'ishowspeed red carpet', 'butcher - smile', 'villain laugh', 'pay back', 'evil glances', 'killer smile'),
        2.0,
    ),
    (
        'laugh_funny',
        re.compile(r'\b(funny|laugh|joke|hilarious|haha|lol|crazy|meme)\b|हंसी|मज़ाक|पागल', re.I),
        ('african kid laughing', 'black man laugh', 'baby laugh 1', 'baby laugh 2', 'crying then laughing', 'african guy laughing', 'ishowspeed crashout'),
        2.1,
    ),
    (
        'money_deal',
        re.compile(r'\b(free|money|rich|profit|deal|secret|hack|trick|million|billion|crore|lakh)\b|फ्री|पैसा|करोड़|लाख|राज़', re.I),
        ('cat flexing money', 'free real estate', 'groovy baby', 'this is exactly what i have been waiting for'),
        2.2,
    ),
    (
        'hype_win',
        re.compile(r"\b(win|won|let's go|lets go|insane|unbelievable|goat|best|first|believe|success|victory|champion|speed|ronaldo)\b|जीत|कमाल|जबरदस्त", re.I),
        ("okay let", 'ishowspeed crashout', 'ishowspeed red carpet', 'beginning to believe', 'good job', 'thumbsup', 'not bad', 'woow beautiful', 'christian bale', 'kaioken'),
        2.1,
    ),
    (
        'sad_fail_rage',
        re.compile(r'\b(cry|crying|sad|lost|fail|failed|broke|hurt|pain|terrible|worst|angry|rage|punch|hate)\b|हार|दुख|रो', re.I),
        ('ishowspeed punches', 'ishowspeed cries ronaldo', 'chinese boy crying', 'angry man punch', 'screaming sheep', 'bernard cribbins', 'black guy crying', 'oh no', 'andrew lincoln - crying'),
        2.1,
    ),
    (
        'cringe_ew',
        re.compile(r'\b(ew|disgusting|weird|gross|awkward|cringe)\b|छी|गंदा', re.I),
        ('ew brother', 'joke wasnt funny'),
        2.2,
    ),
    (
        'chill_focus',
        re.compile(r'\b(chill|relax|calm|easy|all day|look at me|watch this|look)\b|देखो|सुनो', re.I),
        ('bro chill', 'do this all day', 'ashley look at me', 'binoculars', 'fan jaw drops'),
        1.9,
    ),
]


def _resolve_root(config, root=ROOT):
    explicit = config.get('_root')
    if explicit:
        return Path(explicit)
    pub_db = config.get('publishing', {}).get('database_path')
    if pub_db:
        p = Path(pub_db)
        if p.is_absolute():
            # Workspace root sits above database/ or data/profiles/<name>/database/
            for parent in p.parents:
                if (parent / 'data').is_dir() or (parent / 'pipeline').is_dir():
                    return parent
    cwd = Path.cwd()
    if (cwd / 'data' / 'memes_user').is_dir():
        return cwd
    return Path(root)


def meme_directories(config, root=ROOT):
    base = _resolve_root(config, root)
    profile = str(config.get('publishing', {}).get('channel_id', 'default'))
    dirs = []
    explicit = config.get('editing_v12', {}).get('memes_dir')
    if explicit:
        dirs.append(Path(explicit))
    if re.fullmatch(r'[A-Za-z0-9_-]{1,64}', profile):
        dirs.append(base / 'data' / 'creator_assets' / profile / 'memes')
    dirs.append(base / 'data' / 'memes_user')
    if Path(root) == ROOT and base != Path(root) and not config.get('_root'):
        dirs.append(Path(root) / 'data' / 'memes_user')
    seen = set()
    out = []
    for d in dirs:
        try:
            rd = d.resolve()
        except OSError:
            continue
        if rd not in seen and rd.is_dir():
            seen.add(rd)
            out.append(rd)
    return out


def _probe_meme(path):
    try:
        out = subprocess.check_output(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration:stream=codec_type,width,height', '-of', 'json', str(path)],
            text=True,
            timeout=10,
        )
        info = json.loads(out)
        dur = float(info.get('format', {}).get('duration', 0) or 0)
        video = next((s for s in info.get('streams', []) if s.get('codec_type') == 'video'), None)
        if not video or dur <= 0.4:
            return None
        w = int(video.get('width') or 0)
        h = int(video.get('height') or 0)
        if w < 320 or h < 180:
            return None
        has_audio = any(s.get('codec_type') == 'audio' for s in info.get('streams', []))
        return {'duration': dur, 'width': w, 'height': h, 'has_audio': has_audio}
    except Exception:
        return None


def discover_memes(config, root=ROOT):
    """Return usable local meme clips keyed with probed metadata (cached per folder)."""
    allow_explicit = bool(config.get('editing_v12', {}).get('allow_explicit_memes', False))
    items = []
    seen_names = set()
    for folder in meme_directories(config, root):
        cache_file = folder / '.meme_probe_cache.json'
        cache = {}
        try:
            if cache_file.is_file():
                cache = json.loads(cache_file.read_text(encoding='utf-8'))
        except Exception:
            cache = {}
        cache_dirty = False
        for p in sorted(folder.iterdir()):
            if p.is_symlink() or not p.is_file() or p.suffix.lower() not in MEME_EXTS:
                continue
            low = p.name.lower()
            if low in seen_names:
                continue
            if _SKIP_RE.search(low):
                continue
            if not allow_explicit and _EXPLICIT_RE.search(low):
                continue
            st = p.stat()
            sig = f"{st.st_size}:{int(st.st_mtime)}"
            meta = cache.get(p.name)
            if not isinstance(meta, dict) or meta.get('sig') != sig:
                probed = _probe_meme(p)
                if not probed:
                    continue
                meta = {'sig': sig, **probed}
                cache[p.name] = meta
                cache_dirty = True
            seen_names.add(low)
            items.append({
                'path': p,
                'name': p.name,
                'low': low,
                'greenscreen': ('green screen' in low or 'greenscreen' in low),
                'duration': float(meta['duration']),
                'has_audio': bool(meta.get('has_audio', True)),
            })
        if cache_dirty:
            try:
                tmp = folder / '.meme_probe_cache.tmp'
                tmp.write_text(json.dumps(cache, indent=2), encoding='utf-8')
                tmp.replace(cache_file)
            except OSError:
                pass
    return items


def _pick_meme(pool, keywords, used_names, seed_val):
    ranked = []
    for item in pool:
        if item['name'] in used_names:
            continue
        for rank, kw in enumerate(keywords):
            if kw in item['low']:
                dur_penalty = 0.0 if item['duration'] <= 12.5 else 0.5
                ranked.append((rank + dur_penalty, item['name'], item))
                break
    if ranked:
        ranked.sort(key=lambda x: (x[0], x[1]))
        top_score = ranked[0][0]
        close = [row[2] for row in ranked if row[0] <= top_score + 0.5][:3]
        return close[seed_val % len(close)]
    remaining = [m for m in pool if m['name'] not in used_names and m['duration'] <= 4.0] or [m for m in pool if m['name'] not in used_names]
    if not remaining:
        return None
    return remaining[seed_val % len(remaining)]


def select_memes(config, highlight, transcript, duration, root=ROOT):
    """Select up to 2 well-paced meme reaction overlays matching the segment transcript and channel genre."""
    opts = config.get('editing_v12', {})
    creator = config.get('creator_job', {})
    if opts.get('memes_enabled') is False or opts.get('memes_disabled') is True or creator.get('memes_disabled') is True:
        return []
    try:
        dur = float(duration)
    except (TypeError, ValueError):
        return []
    if dur < 12.0:
        return []

    pool = discover_memes(config, root)
    if not pool:
        return []

    from pipeline.music_library import resolve_sound_profile, resolve_edit_style
    sound_profile = resolve_sound_profile(config)
    edit_style = resolve_edit_style(config)
    # Podcasts stay clean editorial cinema without meme video cutaways unless explicitly forced.
    if edit_style == 'podcast' and opts.get('force_memes_in_podcast') is not True:
        return []
    genre_cat_order = {
        'comedy': ('laugh_funny', 'roast_savage', 'shock_wtf', 'cringe_ew', 'money_deal', 'hype_win', 'sad_fail_rage', 'chill_focus'),
        'podcast': ('hype_win', 'money_deal', 'roast_savage', 'chill_focus', 'shock_wtf', 'sad_fail_rage'),
        'mystery': ('shock_wtf', 'chill_focus', 'sad_fail_rage', 'hype_win'),
        'sports': ('hype_win', 'shock_wtf', 'roast_savage', 'laugh_funny'),
    }.get(edit_style)
    # Mystery stays atmospheric with at most 1 subtle reaction beat; comedy leans into rapid cutaways.
    max_memes = 1 if edit_style == 'mystery' else 2

    try:
        vol = max(0.0, min(0.85, float(opts.get('meme_volume', 0.42))))
    except (TypeError, ValueError):
        vol = 0.42

    start_t = float(highlight.get('start', 0.0) or 0.0)
    matches = []
    for seg in (transcript or {}).get('segments', []):
        try:
            rel_t = float(seg['start']) - start_t
            text = str(seg.get('text', ''))
        except (KeyError, TypeError, ValueError):
            continue
        if 3.2 <= rel_t <= dur - 3.0:
            for priority, (cat, rx, keywords, max_dur) in enumerate(_MEME_RULES):
                if rx.search(text):
                    if genre_cat_order:
                        g_pri = genre_cat_order.index(cat) if cat in genre_cat_order else len(genre_cat_order)
                    else:
                        g_pri = priority
                    matches.append((g_pri, rel_t, cat, keywords, max_dur))
                    break

    cues = []
    used = set()
    seed_src = str(highlight.get('transcript') or highlight.get('start') or '0').encode('utf-8', 'ignore')
    seed_base = int.from_bytes(hashlib.blake2b(seed_src, digest_size=4).digest(), 'little')

    if matches:
        matches.sort(key=lambda m: (m[0], m[1]))
        chosen_slots = []
        for _pri, rel_t, cat, keywords, max_dur in matches:
            if all(abs(rel_t - s[0]) >= 8.5 for s in chosen_slots):
                chosen_slots.append((rel_t, cat, keywords, max_dur))
            if len(chosen_slots) >= max_memes:
                break
        chosen_slots.sort(key=lambda s: s[0])
        for idx, (rel_t, cat, keywords, max_dur) in enumerate(chosen_slots):
            meme = _pick_meme(pool, keywords, used, seed_base + idx)
            if not meme:
                continue
            used.add(meme['name'])
            clip_dur = round(min(max_dur, meme['duration'], max(1.0, dur - rel_t - 0.6)), 2)
            if clip_dur < 1.0:
                continue
            # Trim slightly into longer memes where the facial reaction peaks
            trim_start = 0.4 if meme['duration'] > 5.0 else 0.0
            if trim_start + clip_dur > meme['duration']:
                trim_start = 0.0
            cues.append({
                'path': str(meme['path']),
                'name': meme['name'],
                'category': cat,
                'at': round(rel_t, 2),
                'trim_start': round(trim_start, 2),
                'duration': clip_dur,
                'volume': round(vol, 3),
                'greenscreen': meme['greenscreen'],
                'has_audio': meme['has_audio'],
            })
    else:
        # Genre-tailored fallback so even non-matching clips get the channel's signature vibe
        rel_t = round(dur * 0.45, 2)
        if 3.2 <= rel_t <= dur - 3.0:
            fallback_kws = {
                'comedy': ('ishowspeed shocked', 'ishowspeed crashout', 'cat flexing money', 'african kid laughing', 'boom roasted', 'fan jaw drops', 'ayo wtf'),
                'podcast': ('christian bale', 'beginning to believe', 'butcher - smile', 'kaioken'),
                'mystery': ('fan jaw drops', 'ishowspeed shocked', 'blinking white guy', 'anime zoom', 'binoculars', 'what do mean'),
                'sports': ('ishowspeed red carpet', 'christian bale', 'good job', 'thumbsup', 'kaioken'),
            }.get(edit_style, ('not bad', 'blinking white guy', 'christian bale', 'thumbsup'))
            meme = _pick_meme(pool, fallback_kws, used, seed_base)
            if meme:
                clip_dur = round(min(2.0, meme['duration'], max(1.0, dur - rel_t - 0.6)), 2)
                if clip_dur >= 1.0:
                    cues.append({
                        'path': str(meme['path']),
                        'name': meme['name'],
                        'category': sound_profile or edit_style or 'reaction',
                        'at': rel_t,
                        'trim_start': 0.0,
                        'duration': clip_dur,
                        'volume': round(vol, 3),
                        'greenscreen': meme['greenscreen'],
                        'has_audio': meme['has_audio'],
                    })

    return cues[:max_memes]
