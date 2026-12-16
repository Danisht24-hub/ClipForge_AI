"""Validated job-local creative settings; no arbitrary shell or model commands."""
import re
from pathlib import Path
from pipeline.creative_editor import LAYOUTS, region

CATEGORIES=('general','gaming','podcast','irl','interview','educational','motivation','comedy')
DEFAULTS={'gaming':'gaming_split','podcast':'blurred_background','irl':'smart_crop','interview':'blurred_background','educational':'original','motivation':'blurred_background','comedy':'blurred_background','general':'blurred_background'}

def infer_category(text):
    t=text.lower().replace("_"," ").replace("-"," ")
    for category,terms in [('gaming',('gameplay','gaming','facecam','minecraft','fortnite')),('podcast',('podcast','conversation')),('irl',('vlog','irl','walking')),('interview',('interview',)),('educational',('lecture','tutorial','educational')),('motivation',('motivational','motivation')),('comedy',('comedy','funny'))]:
        if any(re.search(r'\b'+term+r'\b',t) for term in terms): return category
    return 'general'

def normalize(raw, hint=''):
    text=str(raw.get('instructions',''))[:2000]; lower=text.lower()
    category=raw.get('category','auto'); category='irl' if category=='vlog' else category
    if category=='auto': category=infer_category(text+' '+hint)
    if category not in CATEGORIES: raise ValueError('Invalid content category')
    layout=raw.get('layout','auto')
    if layout=='auto':
        if 'facecam' in lower or 'gameplay below' in lower: layout='gaming_split'
        elif 'blurred' in lower: layout='blurred_background'
        elif 'center crop' in lower or 'centre crop' in lower: layout='center_crop'
        elif 'full-screen' in lower or 'track' in lower: layout='smart_crop'
        elif 'original framing' in lower: layout='original'
        else: layout=DEFAULTS[category]
    if layout not in LAYOUTS: raise ValueError('Invalid layout')
    # Explicit numeric form settings win; blank fields allow supported instructions.
    count=raw.get('max_clips') or (re.search(r'\b(\d+)\s+clips?\b',lower).group(1) if re.search(r'\b(\d+)\s+clips?\b',lower) else 3)
    maximum=raw.get('max_duration') or (re.search(r'(?:under|at most|max(?:imum)?)\s+(\d+)\s*(?:seconds|s)\b',lower).group(1) if re.search(r'(?:under|at most|max(?:imum)?)\s+(\d+)\s*(?:seconds|s)\b',lower) else 45)
    lo=int(raw.get('min_duration') or 20); hi=int(maximum); count=int(count)
    if not 1<=count<=10 or not 5<=lo<=hi<=120: raise ValueError('Choose 1–10 clips and 5–120 second duration range')
    mode=raw.get('objective','auto')
    if mode=='auto': mode=next((x for x in ('funny','motivational','emotional','informative','exciting') if x in lower),'balanced')
    if mode not in ('balanced','funny','motivational','emotional','informative','exciting'): raise ValueError('Invalid highlight objective')
    s=dict(category=category,layout=layout,max_clips=count,min_duration=lo,max_duration=hi,objective=mode,captions=raw.get('captions',True) not in (False,'off','false','0'),instructions=text,split=float(raw.get('split') or .35),music_volume=float(raw.get('music_volume') if raw.get('music_volume') not in (None,'') else .10))
    if 'no captions' in lower or 'without subtitles' in lower: s['captions']=False
    if not .2<=s['split']<=.5 or not 0<=s['music_volume']<=.3: raise ValueError('Invalid split or music volume')
    if layout=='gaming_split':
        s['facecam']=region(raw.get('facecam') or '0.02,0.02,0.28,0.28')
        s['auto_facecam']=raw.get('auto_facecam') in (True,'yes')
    for key in ('music','outro','brand','caption_color','font','font_size'):
        if raw.get(key): s[key]=raw[key]
    if raw.get('caption_position') not in (None,''):
        pos=float(raw['caption_position'])
        if not 10<=pos<=90: raise ValueError('Caption position must be 10–90%')
        s['caption_position']=pos
    if 'yellow subtitles' in lower or 'yellow captions' in lower: s.setdefault('caption_color','yellow')
    if raw.get('music_disabled') is True or 'no music' in lower:
        s.pop('music',None); s['music_disabled']=True
    return s

def apply_settings(config,s):
    config['creator_job']=s
    config.setdefault('layout',{})['mode']=s['layout']
    for name in ('highlights','highlights_v2','highlights_v3'):
        d=config.setdefault(name,{})
        lo,hi=s['min_duration'],s['max_duration']; mid=(lo+hi)//2
        d.update(min_duration=lo,max_duration=hi,preferred_duration=mid,max_clips=s['max_clips'],candidate_durations=sorted({lo,mid,hi}))
    config.setdefault('quality',{}).update(min_clip_duration=s['min_duration'],max_clip_duration=s['max_duration'])
    sub=config.setdefault('subtitles',{}); colors={'yellow':'&H0000FFFF','white':'&H00FFFFFF','cyan':'&H00FFFF00','green':'&H0000FF00'}
    if s.get('caption_color') in colors: sub['highlight_color']=colors[s['caption_color']]
    if s.get('font') in ('Arial','Verdana','Tahoma','Calibri'): sub['font']=s['font']
    if s.get('font_size'):
        size=int(s['font_size'])
        if not 30<=size<=120: raise ValueError('Font size must be 30–120')
        sub['font_size']=size
    if 'caption_position' in s:
        sub['position_y']=round(s['caption_position']*19.2)
        config.setdefault('layout',{})['adaptive_caption_position']=False
    # V3 objective is a modest keyword bias, not semantic understanding.
    config.setdefault('highlights_v3',{})['creator_objective']=s['objective']
    return config
