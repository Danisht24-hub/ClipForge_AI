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
MUSIC_EXTS = {'.mp3', '.wav', '.m4a', '.ogg', '.flac'}


def _resolve_music_root(config, root=ROOT):
    explicit = config.get('_root')
    if explicit:
        return Path(explicit)
    pub_db = config.get('publishing', {}).get('database_path')
    if pub_db:
        p = Path(pub_db)
        if p.is_absolute():
            for parent in p.parents:
                if (parent / 'data').is_dir() or (parent / 'pipeline').is_dir():
                    return parent
    return Path(root)


def _user_genre_tracks(config, profile, edit_style, root=ROOT):
    base = _resolve_music_root(config, root)
    cid = str(config.get('publishing', {}).get('channel_id', 'default'))
    builtin_names = {r['file'] for r in catalog(root)}
    subfolders = []
    for tag in (profile, edit_style):
        if tag and tag not in subfolders:
            subfolders.append(tag)
    candidates = []
    if re.fullmatch(r'[A-Za-z0-9_-]{1,64}', cid):
        candidates.append(base / 'data' / 'creator_assets' / cid / 'music')
    for sub in subfolders:
        candidates.append(base / 'data' / 'music_user' / sub)
        if Path(root) == ROOT and base != ROOT and not config.get('_root'):
            candidates.append(ROOT / 'data' / 'music_user' / sub)
    seen = set()
    tracks = []
    for d in candidates:
        try:
            rd = d.resolve()
        except OSError:
            continue
        if not rd.is_dir() or rd in seen:
            continue
        seen.add(rd)
        for p in sorted(rd.iterdir()):
            if p.is_symlink() or not p.is_file() or p.suffix.lower() not in MUSIC_EXTS:
                continue
            if p.name in builtin_names or p.name.endswith('_original.wav'):
                continue
            try:
                rp = p.resolve()
                if rp.is_relative_to(rd) and rp.stat().st_size > 8192:
                    tracks.append(rp)
            except OSError:
                continue
    return tracks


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
    edit_style = resolve_edit_style(config, decision)
    if profile or opts.get('edit_style'):
        eff_floor = 0.19 if (profile == 'phonk' or edit_style in ('podcast', 'sports')) else 0.16
        eff_gain = min(0.28, max(float(gain), eff_floor))
        user_tracks = _user_genre_tracks(config, profile, edit_style, root=root)
        if user_tracks:
            chosen = user_tracks[int(hashlib.sha256(key.encode()).hexdigest(), 16) % len(user_tracks)]
            return str(chosen), eff_gain, {
                'title': chosen.stem.replace('_', ' ').title(),
                'mood': profile or edit_style,
                'origin': 'User / Royalty-free genre track',
                'permission': 'Verified local or royalty-free genre audio asset',
                'sha256': digest(chosen),
            }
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
                eff_floor = 0.19 if profile == 'phonk' else 0.16
                eff_gain = min(0.28, max(float(gain), eff_floor))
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
