"""Automation-only limits and media checks; manual Creator Studio edits stay flexible."""
import math
from pathlib import Path
from pipeline.preview_media import probe

MIN_SECONDS=30


def limits(config,source_id=None):
    policy=config.get('automation_policy',{})
    template=config.get('creator_source_templates',{}).get(source_id,{}) if source_id else {}
    lo=max(MIN_SECONDS,int(policy.get('min_duration',MIN_SECONDS)),int(template.get('min_duration',MIN_SECONDS)))
    hi=int(template.get('max_duration',policy.get('max_duration',60)))
    if not lo<=hi<=120: raise ValueError('Automation clip range must be 30–120 seconds')
    return lo,hi


def safe_automatic_layout(config):
    """A source category is not proof of a separate webcam and gameplay feed.

    Never manufacture a facecam from an arbitrary corner in unattended jobs.
    Keep explicit split-screen available in manual Creator Studio only.
    """
    layout=config.setdefault('layout',{})
    creative=config.get('creator_job')
    if layout.get('mode')=='gaming_split' or (isinstance(creative,dict) and creative.get('layout')=='gaming_split'):
        layout['mode']='blurred_background'
        if isinstance(creative,dict):
            creative['layout']='blurred_background'
            creative.pop('facecam',None)
            creative.pop('auto_facecam',None)
        print('[AUTOMATION] Unverified gaming split replaced with full-frame blurred background')
    return layout.get('mode','blurred_background')


def enforce(config,source_id=None):
    lo,hi=limits(config,source_id)
    safe_automatic_layout(config)
    for key in ('highlights','highlights_v2','highlights_v3'):
        config.setdefault(key,{}).update(min_duration=lo,max_duration=hi,preferred_duration=(lo+hi)//2,candidate_durations=sorted({lo,(lo+hi)//2,hi}))
    config.setdefault('quality',{}).update(min_clip_duration=lo,max_clip_duration=hi)
    config.setdefault('pipeline',{})['reuse_highlights']=False
    config['_automation_clip_range']=[lo,hi]
    return lo,hi


def valid_highlight(item,lo,hi):
    try:
        a,b=float(item['start']),float(item['end']); duration=b-a
        return math.isfinite(duration) and a>=0 and lo<=duration<=hi
    except (KeyError,TypeError,ValueError): return False


def verify_media(path,minimum=MIN_SECONDS,maximum=None,vertical=False):
    info=probe(Path(path)); duration=float(info.get('format',{}).get('duration',0))
    videos=[s for s in info.get('streams',[]) if s.get('codec_type')=='video']; audios=[s for s in info.get('streams',[]) if s.get('codec_type')=='audio']
    if not math.isfinite(duration) or duration<minimum or (maximum is not None and duration>maximum+.1): raise ValueError('Rendered clip violates automation duration policy')
    if not videos or not audios: raise ValueError('Rendered clip requires video and audio streams')
    if vertical and not (videos[0].get('width')==1080 and videos[0].get('height')==1920): raise ValueError('Automatic publishing requires 1080×1920 video')
    return duration


def publishing_privacy(config):
    """Only explicitly authorized, channel-bound public mode may publish publicly."""
    policy=config.get('automation_policy',{}); yt=config.get('youtube',{}); pub=config.get('publishing',{})
    if policy.get('mode')!='automatic_public':
        return 'private'
    cid=yt.get('expected_channel_id')
    if not (policy.get('enabled') is True and cid and policy.get('public_channel_consent')==cid
            and yt.get('privacy_status')=='public' and pub.get('privacy_status')=='public'
            and pub.get('auto_upload') is True and pub.get('enabled') is True
            and config.get('duplicates',{}).get('enabled') is True):
        raise ValueError('Public publishing requires verified channel-bound consent and enabled safety controls')
    return 'public'
