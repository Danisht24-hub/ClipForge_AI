"""Conservative automatic-download admission. Estimates are not disk quotas.
The caller holds the shared processing lock; the existing hard-limit watchdog
remains authoritative, including for other writers and underestimated formats.
"""
import math
import re
from pipeline import lifecycle

class StorageDeferred(RuntimeError):
    pass


def headroom(config):
    p = lifecycle.settings(config)
    if not p['protect']:
        return math.inf
    local = lifecycle.storage_stats(config)
    limits = [local['free_bytes'] - p['min_free_gb'] * lifecycle.GIB,
              p['max_media_gb'] * lifecycle.GIB - local['media_bytes']]
    opts = config.get('editing_v12', {})
    if opts.get('enabled') is True:
        cap = float(opts.get('shared_media_gb', 30))
        if not math.isfinite(cap) or not 1 <= cap <= 1000:
            raise StorageDeferred('Invalid shared media budget')
        shared = lifecycle.shared_storage_stats(config)
        limits.extend([cap * lifecycle.GIB - shared['media_bytes'],
                       shared.get('free_bytes', local['free_bytes']) - p['min_free_gb'] * lifecycle.GIB])
    return max(0, min(limits))


def downstream_bytes(duration, max_clips):
    # Mono 16 kHz PCM plus working files, renders, publishing copies and margin.
    return int(1.25 * float(duration) * 32000 + (256 + 160 * max(1, int(max_clips))) * 1024**2)


def require_downstream(config, duration, max_clips):
    need = downstream_bytes(duration, max_clips)
    if headroom(config) < need:
        raise StorageDeferred(f'Need approximately {need / lifecycle.GIB:.2f} GiB for audio and rendering after source recovery')


def format_bytes(f, duration):
    for key in ('filesize', 'filesize_approx'):
        try:
            v = float(f.get(key) or 0)
            if math.isfinite(v) and v > 0:
                return int(v * (1.15 if key == 'filesize' else 1.35))
        except (TypeError, ValueError):
            pass
    try:
        rate = float(f.get('tbr') or f.get('vbr') or f.get('abr') or 0)
        if math.isfinite(rate) and rate > 0:
            return int(rate * 1000 / 8 * duration * 1.5)
    except (TypeError, ValueError):
        pass
    return None


def plan_formats(formats, duration, preferred, budget, max_clips):
    """Choose the highest fitting resolution, favoring muxed at equal height.
    Only known-size mp4 video / m4a audio formats, no DRM or unknown codecs.
    """
    post = downstream_bytes(duration, max_clips)
    candidates = []
    def usable(f):
        return (not f.get('has_drm') and re.fullmatch(r'[A-Za-z0-9_-]+', str(f.get('format_id',''))) and
                format_bytes(f, duration) is not None)
    def audio(f): return f.get('acodec') not in (None, 'none')
    def video(f): return f.get('vcodec') not in (None, 'none')
    known = [f for f in formats if isinstance(f, dict) and usable(f)]
    audios = [f for f in known if audio(f) and not video(f) and f.get('ext') == 'm4a']
    # Smaller valid audio may allow higher resolution; favor better audio at tie.
    for v in known:
        try: height = int(v.get('height') or 0)
        except (TypeError, ValueError): continue
        if not video(v) or v.get('ext') != 'mp4' or not min(480, preferred) <= height <= preferred: continue
        size = format_bytes(v, duration)
        for a in ([None] if audio(v) else audios):
            combined = size + (format_bytes(a, duration) if a else 0)
            # Merging peak: source streams + output, plus mux overhead. Post peak:
            # completed media + extracted audio/render/store working budget.
            peak = max(int(combined * (2.10 if a else 1.05)), combined + post)
            if peak <= budget:
                ids = [str(v['format_id'])] + ([str(a['format_id'])] if a else [])
                candidates.append((height, a is None, -peak, ids, peak))
    if not candidates:
        raise StorageDeferred(f'No estimated source format fits remaining media budget ({budget / lifecycle.GIB:.2f} GiB); no download started')
    height, _, _, ids, peak = max(candidates)
    return dict(height=height, ids=ids, peak_bytes=peak, selector='+'.join(ids))


def adaptive_timeout(settings, workspace, video_id):
    """Keep explicit short timeouts; extend ordinary jobs only from verified duration.
    The independent silence watchdog remains active; never extend indefinitely.
    """
    import json
    from pathlib import Path
    base=float(settings.get('job_timeout_seconds',7200))
    if base<7200 or settings.get('adaptive_job_timeout',True) is not True: return base
    try:
        cap=max(base,min(86400,float(settings.get('max_job_timeout_seconds',28800))))
        info=json.loads((Path(workspace)/'verified_duration.json').read_text(encoding='utf-8'))
        duration=float(info['duration'])
        if info['video_id']==video_id and math.isfinite(duration) and duration>0:
            return max(base,min(cap,900+1.5*duration))
    except (OSError,ValueError,TypeError,KeyError): pass
    return base
