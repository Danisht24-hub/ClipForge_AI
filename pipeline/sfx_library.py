"""Built-in procedural SFX and optional per-profile custom SFX cues.

All bundled sound effects are original procedural waveforms verified by SHA-256.
Users may also place their own licensed .wav/.mp3/.ogg/.flac files inside
data/creator_assets/<profile>/sfx/.
"""
import hashlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SFX_EXTS = {'.wav', '.mp3', '.ogg', '.flac', '.m4a'}


def _sfx_root(root=ROOT):
    candidate = Path(root) / 'assets' / 'sfx_builtin'
    if (candidate / 'catalog.json').is_file():
        return candidate
    return ROOT / 'assets' / 'sfx_builtin'


def catalog(root=ROOT):
    folder = _sfx_root(root)
    manifest = folder / 'catalog.json'
    if not manifest.is_file():
        return []
    rows = json.loads(manifest.read_text(encoding='utf-8'))
    return [r for r in rows if re.fullmatch(r'[a-z0-9_]+\.(?:wav|mp3)', r.get('file', ''))]


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def seed(root, target):
    """Idempotently copy bundled SFX into profile assets without overwriting user files."""
    target = Path(target)
    if not target.resolve().is_relative_to((Path(root) / 'data' / 'creator_assets').resolve()):
        raise ValueError('SFX library is outside the profile asset directory')
    folder = _sfx_root(root)
    added = 0
    for row in catalog(root):
        src = folder / row['file']
        dst = target / row['file']
        if dst.exists():
            continue
        if not src.is_file() or digest(src) != row['sha256']:
            raise ValueError('Built-in SFX integrity check failed: ' + row['file'])
        target.mkdir(parents=True, exist_ok=True)
        tmp = target / (uuid.uuid4().hex + '.tmp')
        try:
            shutil.copyfile(src, tmp)
            try:
                os.link(tmp, dst)
                added += 1
            except FileExistsError:
                pass
            except OSError:
                try:
                    stream = dst.open('xb')
                except FileExistsError:
                    pass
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


def custom_sfx_files(root, profile):
    """Return sorted user-provided custom SFX paths in the profile's sfx directory."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', str(profile or '')):
        return []
    base = (Path(root) / 'data' / 'creator_assets' / profile / 'sfx').resolve()
    if not base.is_dir():
        return []
    builtins = {r['file'] for r in catalog(root)}
    out = []
    for p in sorted(base.iterdir()):
        if p.name in builtins or p.is_symlink() or p.suffix.lower() not in SFX_EXTS:
            continue
        try:
            resolved = p.resolve()
            if resolved.is_relative_to(base) and resolved.is_file() and resolved.stat().st_size > 256:
                out.append(resolved)
        except OSError:
            continue
    return out


def _verified_builtins(root=ROOT):
    folder = _sfx_root(root)
    by_role = {}
    for row in catalog(root):
        path = folder / row['file']
        if path.is_file() and digest(path) == row['sha256']:
            by_role[row.get('role', row['file'])] = path.resolve()
    return by_role


def select_cues(config, highlight, transcript, duration, root=ROOT):
    """Select subtle hook & transition SFX timestamps aligned with clip pacing."""
    opts = config.get('editing_v12', {})
    creator = config.get('creator_job', {})
    if opts.get('sfx_enabled') is False or opts.get('sfx_disabled') is True or creator.get('sfx_disabled') is True:
        return []
    try:
        dur = float(duration)
    except (TypeError, ValueError):
        return []
    if dur < 12.0:
        return []

    raw_vol = creator.get('sfx_volume', opts.get('sfx_volume', 0.22))
    try:
        vol = max(0.0, min(0.5, float(raw_vol)))
    except (TypeError, ValueError):
        vol = 0.22
    if vol <= 0.0:
        return []

    builtins = _verified_builtins(root)
    profile = str(config.get('publishing', {}).get('channel_id', 'default'))
    custom = custom_sfx_files(root, profile)
    hook_path = builtins.get('hook') or (custom[0] if custom else None)
    if not hook_path and not builtins and not custom:
        return []

    accent_pool = [p for role in ('boom', 'scratch', 'ding', 'accent', 'impact', 'payoff') if role in builtins for p in (builtins[role],)]
    if custom:
        accent_pool = custom + accent_pool
    if not accent_pool and hook_path:
        accent_pool = [hook_path]

    cues = []
    if hook_path:
        cues.append({'path': str(hook_path), 'at': 0.06, 'volume': round(vol, 3)})

    from pipeline.music_library import resolve_sound_profile, resolve_edit_style
    sound_profile = resolve_sound_profile(config)
    edit_style = resolve_edit_style(config)

    # Genre-specific SFX spacing & preferred audio feel
    min_gap = 4.6 if edit_style == 'comedy' else 7.0 if edit_style == 'podcast' else 6.0
    max_hits = 5 if edit_style == 'comedy' else 4
    start_t = float(highlight.get('start', 0.0) or 0.0)
    candidates = []
    for seg in (transcript or {}).get('segments', []):
        try:
            rel_t = float(seg['start']) - start_t
            text = str(seg.get('text', ''))
        except (KeyError, TypeError, ValueError):
            continue
        if 3.6 <= rel_t <= dur - 2.2:
            low = text.lower()
            role_pref = 'boom' if edit_style == 'podcast' else 'shimmer' if edit_style == 'mystery' else 'pop'
            weight = 1
            if re.search(r'\b(wait|what|no way|stop|hold on|actually)\b|रुको|क्या|अरे|लेकिन', low):
                role_pref = 'scratch'
                weight = 3
            elif re.search(r'\b(crazy|insane|shocked|impossible|unbelievable|bro|omg)\b|पागल|कमाल|असली|!', low):
                role_pref = 'impact' if edit_style == 'mystery' else 'boom'
                weight = 3
            elif re.search(r'\b(\d+|million|billion|crore|lakh|secret|truth|first|percent)\b|सच|राज़|%', low):
                role_pref = 'shimmer' if edit_style == 'mystery' else 'ding'
                weight = 2
            elif '?' in low:
                role_pref = 'scratch' if edit_style == 'mystery' else 'pop'
                weight = 2
            candidates.append((weight, rel_t, role_pref))

    picked = []
    if candidates:
        candidates.sort(key=lambda item: (-item[0], item[1]))
        for _w, rel_t, role_pref in candidates:
            if all(abs(rel_t - p[0]) >= min_gap for p in picked):
                picked.append((rel_t, role_pref))
            if len(picked) >= max_hits:
                break
        picked.sort(key=lambda item: item[0])
    else:
        for frac, role_pref in ((0.28, 'ding'), (0.55, 'boom'), (0.78, 'payoff')):
            rel_t = round(dur * frac, 2)
            if 4.0 <= rel_t <= dur - 2.2 and all(abs(rel_t - p[0]) >= min_gap for p in picked):
                picked.append((rel_t, role_pref))

    for idx, (rel_t, role_pref) in enumerate(picked):
        if custom and idx == 0:
            sfx_path = custom[0]
        else:
            sfx_path = builtins.get(role_pref) or accent_pool[idx % len(accent_pool)]
        cues.append({'path': str(sfx_path), 'at': round(rel_t, 2), 'volume': round(vol * 0.92, 3)})

    return cues[:5]
