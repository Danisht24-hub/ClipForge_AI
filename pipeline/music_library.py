"""Offline built-in music; no third-party downloads or network calls.

Only the explicitly catalogued built-in tracks participate in auto selection.
User-imported tracks are selectable manually and keep their original files.
"""
import hashlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path

AUTO = '__auto__'
ROOT = Path(__file__).resolve().parents[1]


def catalog(root=ROOT):
    folder = Path(root) / 'assets' / 'music_builtin'
    if not (folder / 'catalog.json').is_file():
        return []
    rows = json.loads((folder / 'catalog.json').read_text(encoding='utf-8'))
    return [r for r in rows if re.fullmatch(r'[a-z0-9_]+\.mp3', r['file'])]


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def seed(root, target):
    """Idempotent copy; never overwrite user assets or trust colliding names."""
    target = Path(target)
    if not target.resolve().is_relative_to((Path(root)/'data'/'creator_assets').resolve()):
        raise ValueError('Music library is outside the profile asset directory')
    folder = Path(root) / 'assets' / 'music_builtin'
    added = 0
    for row in catalog(root):
        src = folder / row['file']; dst = target / row['file']
        if dst.exists():
            continue
        if not src.is_file() or digest(src) != row['sha256']:
            raise ValueError('Built-in music integrity check failed: ' + row['file'])
        target.mkdir(parents=True, exist_ok=True)
        tmp = target / (uuid.uuid4().hex + '.tmp')
        try:
            shutil.copyfile(src, tmp)
            # Exclusive creation protects even concurrent initializations.
            try:
                os.link(tmp, dst)
                added += 1
            except FileExistsError:
                pass
            except OSError:
                # Some removable filesystems do not support hard links.
                try: stream=dst.open('xb')
                except FileExistsError: pass
                else:
                    try:
                        with stream, tmp.open('rb') as incoming:
                            shutil.copyfileobj(incoming, stream)
                        added += 1
                    except BaseException:
                        dst.unlink(missing_ok=True)
                        raise
        finally:
            tmp.unlink(missing_ok=True)
    return added


def resolve_sound_profile(config, decision=None):
    """Return channel genre audio profile: 'comedy', 'phonk', 'mystery', or None."""
    opts = config.get('editing_v12', {})
    explicit = str(opts.get('sound_profile') or '').strip().lower()
    if explicit in ('comedy', 'phonk', 'mystery'):
        return explicit
    cid = str(config.get('publishing', {}).get('channel_id', '')).lower()
    cname = str(config.get('automation_policy', {}).get('channel_name', '')).lower()
    ident = f"{cid} {cname}"
    if 'rush' in ident:
        return 'comedy'
    if 'pod' in ident:
        return 'phonk'
    if 'irl' in ident:
        return 'mystery'
    return None


def resolve_edit_style(config, decision=None):
    """Map channel genre, niche and clip category to a distinct edit style."""
    opts = config.get('editing_v12', {})
    explicit_style = str(opts.get('edit_style') or '').strip().lower()
    if explicit_style in ('podcast', 'comedy', 'mystery', 'sports', 'default'):
        return explicit_style
    profile = resolve_sound_profile(config, decision)
    if profile == 'phonk':
        return 'podcast'
    if profile == 'mystery':
        return 'mystery'
    if profile == 'comedy':
        return 'comedy'
    category = str((decision or {}).get('classification', {}).get('category') or '').strip().lower()
    niche = str(opts.get('niche') or '').strip().lower()
    cid = str(config.get('publishing', {}).get('channel_id', '')).lower()
    cname = str(config.get('automation_policy', {}).get('channel_name', '')).lower()
    ident = f"{cid} {cname} {niche} {category}"
    if any(k in ident for k in ('podcast', 'interview', 'motiv', 'mindset', 'business')):
        return 'podcast'
    if any(k in ident for k in ('mystery', 'crime', 'thriller', 'horror', 'documentary', 'irl')):
        return 'mystery'
    if any(k in ident for k in ('sports', 'cricket', 'football', 'fight', 'boxing', 'wwe')):
        return 'sports'
    if any(k in ident for k in ('comedy', 'meme', 'funny', 'gaming', 'reaction', 'laugh')):
        return 'comedy'
    return 'default'


def resolve_channel_handle(config):
    """Return a clean ASS-safe channel display handle (e.g. '@ChannelName') if configured."""
    sub_handle = str(config.get('subtitles', {}).get('channel_handle') or '').strip()
    if sub_handle:
        clean = sub_handle.replace('\\', '').replace('{', '').replace('}', '').strip()
        return clean if clean.startswith('@') else f'@{clean}'
    cname = str(config.get('automation_policy', {}).get('channel_name') or '').strip()
    yt_title = str(config.get('youtube', {}).get('channel_title') or '').strip()
    cid = str(config.get('publishing', {}).get('channel_id') or '').strip()
    raw = cname or yt_title or (cid if cid and cid.lower() != 'default' else '')
    raw = raw.replace('\\', '').replace('{', '').replace('}', '').strip()
    if not raw:
        return ''
    return raw if raw.startswith('@') else f'@{raw}'


def genre_catalog(root=ROOT):
    folder = Path(root) / 'assets' / 'music_genres'
    if not (folder / 'catalog.json').is_file():
        return []
    rows = json.loads((folder / 'catalog.json').read_text(encoding='utf-8'))
    return [r for r in rows if re.fullmatch(r'[a-z0-9_]+\.mp3', r['file'])]


def select(config, settings, decision, highlight, root=ROOT):
    opts = config.get('editing_v12', {})
    if settings.get('music_disabled'):
        return None, 0, None
    track = settings.get('music') or opts.get('default_music')
    gain = settings.get('music_volume', .06) if settings.get('music') else opts.get('default_music_volume', .06)
    if track != AUTO:
        if track and Path(track).is_file():
            for row in (*catalog(root), *genre_catalog(root)):
                if Path(track).name==row['file'] and digest(track)==row['sha256']:
                    return track,gain,{k:row[k] for k in ('title','mood','origin','permission','sha256')}
        return track, gain, None
    context = config.get('_source_context', {})
    key = f"{config.get('publishing',{}).get('channel_id','default')}:{context.get('url')}:{highlight.get('start')}:{highlight.get('rank')}"
    profile = resolve_sound_profile(config, decision)
    if profile:
        g_rows = [r for r in genre_catalog(root) if r['mood'] == profile]
        g_folder = Path(root) / 'assets' / 'music_genres'
        if not g_rows and Path(root) != ROOT:
            g_rows = [r for r in genre_catalog(ROOT) if r['mood'] == profile]
            g_folder = ROOT / 'assets' / 'music_genres'
        if g_rows:
            row = g_rows[int(hashlib.sha256(key.encode()).hexdigest(), 16) % len(g_rows)]
            path = g_folder / row['file']
            if path.is_file() and digest(path) == row['sha256']:
                # Give phonk & mystery beds slightly clearer presence under sidechain ducking
                eff_gain = max(float(gain), 0.085) if profile in ('phonk', 'mystery') else float(gain)
                return str(path.resolve()), eff_gain, {k: row[k] for k in ('title','mood','origin','permission','sha256')}
    category = decision['classification']['category']
    text = str(highlight.get('transcript', '')).lower()
    mood = 'calm' if category in ('podcast', 'general') else 'energy' if category in ('gaming', 'sports', 'reaction') else 'uplift'
    if mood == 'calm' and re.search(r'\b(success|dream|discipline|motivation|achieve)\b', text):
        mood = 'uplift'
    folder = Path(root) / 'assets' / 'music_builtin'
    choices = [r for r in catalog(root) if r['mood'] == mood]
    if not choices:
        raise ValueError('Built-in music catalogue missing')
    row = choices[int(hashlib.sha256(key.encode()).hexdigest(),16) % len(choices)]
    path = folder / row['file']
    if not path.is_file() or digest(path) != row['sha256']:
        raise ValueError('Built-in music integrity check failed')
    return str(path.resolve()), gain, {k: row[k] for k in ('title','mood','origin','permission','sha256')}


def previews(root, target):
    """List only intact built-in copies; user files stay out of license claims."""
    result = []
    for row in catalog(root):
        path = Path(target) / row['file']
        if path.is_file() and digest(path)==row['sha256']:
            result.append(row)
    return result
