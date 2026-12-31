"""Instagram Reels ready export pack and optional Meta Graph API publisher.

Generates ready-to-upload IG Reels packages (hardlinked MP4 + IG-tailored
caption/hashtags + daily 3-slot schedule manifest) inside output/instagram_ready/.
Automated unattended Instagram Graph API publishing requires an Instagram
Professional account, Meta App Token, and a public HTTPS URL for media fetch.
"""
import json
import os
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse


def _ig_hashtags(item, sound_profile=None):
    base = [t.strip() for t in (item.get('hashtags') or []) if str(t).startswith('#')]
    ig_tags = [t.replace('#Shorts', '#Reels') for t in base]
    extras = {
        'comedy': ['#FunnyReels', '#Memes', '#ComedyReels'],
        'phonk': ['#Phonk', '#Motivation', '#PodcastClips'],
        'mystery': ['#Mystery', '#Storytime', '#ViralReels'],
    }.get(sound_profile, ['#ViralReels', '#Explore'])
    for tag in [*extras, '#ReelsIndia', '#TrendingReels']:
        if tag.lower() not in {x.lower() for x in ig_tags}:
            ig_tags.append(tag)
        if len(ig_tags) >= 8:
            break
    return ig_tags[:8]


def build_ig_caption(item, sound_profile=None):
    title = str(item.get('title') or '').strip()
    transcript = str(item.get('transcript') or '').strip()
    lead = title or (transcript[:120].rsplit(' ', 1)[0] + '...' if len(transcript) > 120 else transcript)
    tags = _ig_hashtags(item, sound_profile)
    lines = [lead]
    if transcript and transcript.lower() != lead.lower():
        snippet = transcript[:220].rsplit(' ', 1)[0] + ('...' if len(transcript) > 220 else '')
        lines.append(snippet)
    lines.append('Follow for daily clips!')
    lines.append(' '.join(tags))
    return '\n\n'.join(p for p in lines if p)


def _export_dir(config, channel_id):
    explicit_root = config.get('_root')
    if explicit_root:
        return Path(explicit_root).resolve() / 'output' / 'instagram_ready' / channel_id
    pub_db = config.get('publishing', {}).get('database_path')
    if pub_db:
        p = Path(pub_db)
        if p.is_absolute():
            for parent in p.parents:
                if (parent / 'workspace.account.json').is_file() or (parent / 'clipforge.py').is_file():
                    return parent / 'output' / 'instagram_ready' / channel_id
    clips_dir = config.get('paths', {}).get('clips') or config.get('pipeline', {}).get('paths', {}).get('clips')
    if clips_dir:
        return Path(clips_dir).resolve().parent / 'instagram_ready' / channel_id
    return Path('output/instagram_ready') / channel_id


def export_ig_ready(config, publishing_metadata):
    """Export rendered clips with IG captions and a 3/day schedule manifest."""
    if not publishing_metadata:
        return []
    if config.get('instagram', {}).get('export_ready', True) is False:
        return []

    from pipeline.music_library import resolve_sound_profile
    sound_profile = resolve_sound_profile(config)
    channel_id = re.sub(r'[^A-Za-z0-9_-]', '_', str(config.get('publishing', {}).get('channel_id', 'default')))
    dest_dir = _export_dir(config, channel_id)
    times = config.get('lifecycle', {}).get('publish_times', ['10:00', '14:00', '18:00'])

    manifest_path = dest_dir / 'ig_schedule_manifest.json'
    manifest = []
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        except Exception:
            manifest = []
    known = {row.get('clip_id') for row in manifest if isinstance(row, dict)}
    exported = []
    now = datetime.now(timezone.utc)

    for idx, item in enumerate(publishing_metadata):
        vp = Path(str(item.get('video_path') or ''))
        if not vp.is_file():
            continue
        dest_dir.mkdir(parents=True, exist_ok=True)
        clip_id = item.get('clip_id') or vp.stem
        out_mp4 = dest_dir / f'{clip_id}.mp4'
        if not out_mp4.exists():
            try:
                os.link(vp, out_mp4)
            except OSError:
                shutil.copy2(vp, out_mp4)
        caption = build_ig_caption(item, sound_profile)
        cap_file = dest_dir / f'{clip_id}.caption.txt'
        cap_file.write_text(caption, encoding='utf-8')
        slot_idx = len(manifest) + len(exported)
        day_offset = slot_idx // max(1, len(times))
        slot_time = times[slot_idx % len(times)]
        entry = {
            'clip_id': clip_id,
            'video': str(out_mp4),
            'caption_file': str(cap_file),
            'sound_profile': sound_profile,
            'suggested_date': (now.date() + timedelta(days=day_offset)).isoformat(),
            'suggested_time': slot_time,
            'status': 'ready_for_instagram',
        }
        if clip_id not in known:
            manifest.append(entry)
            known.add(clip_id)
        exported.append(entry)

    if exported:
        tmp = dest_dir / 'ig_schedule_manifest.tmp'
        tmp.write_text(json.dumps(manifest[-200:], indent=2, ensure_ascii=False), encoding='utf-8')
        tmp.replace(manifest_path)
    return exported


def validate_graph_api_config(ig_config):
    """Validate prerequisites for official Meta Instagram Graph API Reels publishing."""
    if not isinstance(ig_config, dict):
        raise ValueError('Instagram configuration must be a mapping.')
    ig_user_id = str(ig_config.get('ig_user_id') or '').strip()
    token = str(ig_config.get('access_token') or '').strip()
    public_base = str(ig_config.get('public_media_base_url') or '').strip()
    if not ig_user_id or not token:
        raise ValueError('Instagram Graph API requires ig_user_id and access_token (Instagram Professional account + Meta App).')
    parsed = urlparse(public_base)
    if parsed.scheme != 'https' or not parsed.netloc:
        raise ValueError('Instagram Graph API requires a public HTTPS media host (public_media_base_url).')
    return {'ig_user_id': ig_user_id, 'public_media_base_url': public_base.rstrip('/')}
