"""Conservative, evidence-based editing for unattended clips. No network model calls."""
import copy
import hashlib
import json
import math
import re
import subprocess
from pathlib import Path

VERSION = '2.0.6'
EVIDENCE_VERSION = 1
LAYOUT_ALIASES = {
    'face_guided_crop': 'smart_crop',
    'blurred_background_fallback': 'blurred_background',
}


def canonical_layout(layout):
    """Map renderer fallback names onto canonical layout names."""
    return LAYOUT_ALIASES.get(layout, layout)
CUES = {
    'sports': r'\b(tennis|basketball|football|soccer|cricket|boxing|wrestling|wwe|wrestlemania|cheese rolling|cheese rolling race|manchester united|man united|on the court|real life sport)\b',
    'irl': r'\b(irl|in real life|vlog|travel|street interview|walking tour|travel vlog|in person|meet and greet)\b',
    'podcast': r'\b(podcast|podcast episode|long form conversation|talk show|interview with)\b',
    'gaming': r'\b(gameplay|gaming|minecraft|fortnite|roblox|valorant|counter strike|call of duty|gta|video game|ea sports fc|fifa)\b',
    'reaction': r'\b(reacts? to|reaction video|watching a video)\b',
}
GAMES = r'\b(minecraft|fortnite|roblox|valorant|counter strike|call of duty|gta|video game|ea sports fc|fifa)\b'


def classify(title, text='', hint='general'):
    """Title/clip text evidence; the source category alone cannot select a split."""
    title = re.sub(r'[_–—-]', ' ', str(title or '').lower())
    text = str(text or '').lower()
    title_hits = {k for k, pat in CUES.items() if re.search(pat, title)}
    if re.search(r'पॉडकास्ट|इंटरव्यू|साक्षात्कार', title): title_hits.add('podcast')
    # Sports may be the discussion topic of a clearly identified podcast.
    if 'podcast' in title_hits and not title_hits.intersection({'irl','gaming','reaction'}): title_hits.discard('sports')
    clip_hits = {k for k, pat in CUES.items() if re.search(pat, text)}
    # Sports-game titles are ambiguous unless a game is explicitly identified.
    if 'sports' in title_hits and 'gaming' in title_hits:
        if re.search(GAMES, title) and 'irl' not in title_hits:
            title_hits.discard('sports')
        else:
            return {'category':'general','confidence':'low','reason':'conflicting title cues'}
    if 'irl' in title_hits and 'sports' in title_hits: title_hits.discard('irl')
    if len(title_hits)==1:
        kind=next(iter(title_hits))
        # A conflicting strong clip cue can indicate a change of scene/topic.
        if kind=='gaming' and clip_hits.intersection({'irl','sports'}):
            return {'category':'general','confidence':'low','reason':'mixed gameplay/IRL cues'}
        return {'category':kind,'confidence':'high','reason':'explicit source title cue'}
    if not title_hits and len(clip_hits)==1 and hint in ('general',next(iter(clip_hits))):
        return {'category':next(iter(clip_hits)),'confidence':'medium','reason':'clip transcript cue'}
    return {'category':'general','confidence':'low','reason':'uncertain or conflicting evidence'}


def _frame_usable(gray, foreground=False):
    """Recognize spatial detail in low-key footage, not just average luma.

    Use the actual central landscape strip for a known blurred-background
    render. A tiny logo or subtitle line on black is not sufficient evidence.
    """
    import numpy as np
    h,w=gray.shape
    if foreground:
        # 16:9 fit across a 9:16 canvas occupies about 32% of its height.
        gray=gray[int(h*.355):int(h*.65),:]
    # Preserve the existing normal-exposure criterion. The extra spatial
    # detail rule is a fallback for genuinely dark footage only.
    if gray.mean()>=247: return False
    if gray.std()>=7 and gray.mean()>10:
        return True
    h,w=gray.shape
    if h<6 or w<12: return False
    # Fixed grid of 6x12 cells; crop only the few excess edge pixels.
    bh,bw=h//6,w//12
    tiles=gray[:bh*6,:bw*12].reshape(6,bh,12,bw).transpose(0,2,1,3)
    detailed=(tiles.std(axis=(2,3))>=6)&((tiles>24).mean(axis=(2,3))>=.12)
    distributed=(detailed.sum()>=8 and detailed.any(axis=1).sum()>=3
                 and detailed.any(axis=0).sum()>=3)
    # Low-key subject detail must occupy a meaningful part of the picture.
    return bool(gray.std()>=7 and (gray>24).mean()>=.055 and distributed)


def _opencv_sample_quality(path, start, duration, count=8, layout=None):
    """Bounded frame probes with portrait-aware sampling."""
    import cv2
    import numpy as np
    cap=cv2.VideoCapture(str(path)); good=0; read=0; vertical=False
    try:
        for t in np.linspace(start+.05*duration,start+.95*duration,count):
            cap.set(cv2.CAP_PROP_POS_MSEC,float(t)*1000)
            ok,frame=cap.read()
            if not ok or frame is None: continue
            read+=1; h,w=frame.shape[:2]; vertical=abs(w/h-9/16)<.035
            height=170 if vertical else 96
            small=cv2.resize(frame,(96,height),interpolation=cv2.INTER_AREA)
            gray=cv2.cvtColor(small,cv2.COLOR_BGR2GRAY)
            if _frame_usable(gray,vertical and canonical_layout(layout)=='blurred_background'): good+=1
    finally: cap.release()
    passed=read>=math.ceil(count*.75) and good>=math.ceil(count*.75)
    if not passed:
        return ffmpeg_sample_quality(path,start,duration,count,layout)
    return {'samples':count,'readable':read,'usable':good,'vertical':vertical,'pass':passed,'backend':'opencv','metric':'spatial-detail-v2'}


def sample_quality(path,start,duration,count=8,layout=None):
    try: return _opencv_sample_quality(path,start,duration,count,layout)
    except Exception: return ffmpeg_sample_quality(path,start,duration,count,layout)


def ffmpeg_sample_quality(path,start,duration,count=8,layout=None):
    import numpy as np
    from pipeline.preview_media import probe
    try:
        info=probe(path)
        video=next(s for s in info['streams'] if s.get('codec_type')=='video')
        vertical=abs(video['width']/video['height']-9/16)<.035
        end=min(start+duration,float(info['format']['duration']))
        if end<=start: raise ValueError('Invalid sample interval')
    except (ValueError,KeyError,StopIteration,TypeError,ZeroDivisionError):
        return {'samples':count,'readable':0,'usable':0,'vertical':False,'pass':False,'backend':'ffmpeg','metric':'spatial-detail-v2'}
    read=good=0; height=170 if vertical else 96
    for t in np.linspace(start+.05*(end-start),start+.95*(end-start),count):
        try:
            result=subprocess.run(['ffmpeg','-v','error','-nostdin','-ss',str(float(t)),'-threads','2','-i',str(path),'-map','0:v:0','-frames:v','1','-vf',f'scale=96:{height}:flags=area,format=gray','-threads','1','-f','rawvideo','-'],capture_output=True,timeout=20,check=True)
            gray=np.frombuffer(result.stdout,dtype=np.uint8)
            if gray.size!=96*height: continue
            read+=1
            if _frame_usable(gray.reshape(height,96),vertical and canonical_layout(layout)=='blurred_background'): good+=1
        except (OSError,subprocess.SubprocessError): continue
    return {'samples':count,'readable':read,'usable':good,'vertical':vertical,'pass':read>=math.ceil(count*.75) and good>=math.ceil(count*.75),'backend':'ffmpeg','metric':'spatial-detail-v2'}


def source_classification(config,source,text):
    cls=classify(source.get('title'),text,source.get('category'))
    # A verified, explicitly configured podcast/interview source is useful
    # context, but does not authorize a destructive crop or gameplay split.
    if (cls['category']=='general' and cls['confidence']=='low'
            and source.get('verified_category') in ('podcast','interview')
            and config.get('editing_v12',{}).get('niche')=='podcast'
            and not any(re.search(CUES[k],str(source.get('title','')).lower()) for k in ('gaming','irl','reaction','sports'))):
        return {'category':'podcast','confidence':'medium','reason':'verified configured podcast source; full-frame layout'}
    # A broad source label (e.g. gaming) describes a channel, not every
    # individual segment. Accept only unambiguous explicit format cues here,
    # never place names, generic sports words or conflicting titles.
    if cls['confidence']=='low' and cls.get('reason')=='uncertain or conflicting evidence':
        t=re.sub(r'[_–—-]', ' ', str(source.get('title') or '').lower())
        x=re.sub(r'[_–—-]', ' ', str(text or '').lower())
        if not any(re.search(p,t) for p in CUES.values()):
            candidates={k for k,p in CUES.items() if re.search(p,x)}
            explicit={'sports':r'\b(cheese rolling|on the court|real life sport)\b',
                      'irl':r'\b(street interview|walking tour|travel vlog|meet and greet)\b'}
            if len(candidates)==1:
                kind=next(iter(candidates))
                if kind in explicit and re.search(explicit[kind],x) and config.get('editing_v12',{}).get('niche','mixed') in ('gaming','mixed'):
                    return {'category':kind,'confidence':'medium','reason':'explicit segment format cue; full-frame layout'}
    return cls


def uncategorized_policy_enabled(config):
    opts=config.get('editing_v12',{})
    policy=config.get('automation_policy',{})
    return (opts.get('enabled') is True and opts.get('allow_uncategorized_full_frame',True) is True
            and not opts.get('require_manual_review') and policy.get('enabled') is not False
            and policy.get('mode') in ('automatic_private','automatic_public'))


def uncategorized_full_frame_allowed(config,source,text,cls,layout):
    """Permit an unclassified highlight without inventing a predicted category.

    Only verified configured remote sources, automatic profiles, full-frame
    rendering and usable real transcript evidence qualify. Conflicting format
    cues or known niche mismatches always retain the review hold. Media and
    authorization validation and duplicate checks still run independently.
    """
    if not uncategorized_policy_enabled(config) or canonical_layout(layout) not in ('original','blurred_background'):
        return False
    if cls.get('category')!='general' or cls.get('confidence')!='low' or cls.get('reason')!='uncertain or conflicting evidence':
        return False
    if not source.get('url') or not source.get('verified_category') or not str(source.get('title') or '').strip():
        return False
    if not isinstance(text,str) or len(re.findall(r'\b\w+\b',text))<8:
        return False
    title=re.sub(r'[_–—-]',' ',str(source['title']).lower())
    words=re.sub(r'[_–—-]',' ',text.lower())
    cues={k for k,p in CUES.items() if re.search(p,title) or re.search(p,words)}
    if re.search(r'पॉडकास्ट|इंटरव्यू|साक्षात्कार',title+' '+words): cues.add('podcast')
    if len(cues)>1: return False
    niche=config.get('editing_v12',{}).get('niche','mixed')
    category=source['verified_category']
    if niche=='mixed': return True
    if niche=='gaming':
        return category in ('general','gaming','irl','comedy') and cues.issubset({'gaming','irl','sports','reaction'})
    if niche=='podcast':
        return category in ('podcast','interview') and cues.issubset({'podcast'})
    return False


def decide(config, path, highlight):
    opts=config.get('editing_v12',{}); source=config.get('_source_context',{})
    cls=source_classification(config,source,highlight.get('transcript'))
    try: visual=sample_quality(path,highlight['start'],highlight['end']-highlight['start'])
    except Exception: visual={'pass':False,'vertical':False,'readable':0,'usable':0}
    kind=cls['category']; mode='original' if visual['vertical'] else 'blurred_background'; region=None
    # A face alone is not proof of a webcam. Require a user-confirmed layout for
    # this source AND explicit gameplay metadata AND stable corner detection.
    requested=config.get('creator_source_templates',{}).get(source.get('source_id'),{}).get('requested_layout','auto')
    if kind=='gaming' and cls['confidence']=='high' and requested in ('auto','gaming_split') and opts.get('allow_verified_facecam') is True:
        sid=source.get('source_id'); trusted=opts.get('verified_facecams',{}).get(sid)
        if trusted:
            from pipeline.creative_editor import region as validate_region
            from pipeline.creator_tracking import corner_facecam
            try:
                x,y,w,h=validate_region(trusted)
                estimate=corner_facecam(path,highlight['start'],highlight['end']-highlight['start'],config.get('layout',{}).get('yunet_model'))
                if estimate:
                    ex,ey,ew,eh=estimate; cx,cy=ex+ew/2,ey+eh/2
                    if x<=cx<=x+w and y<=cy<=y+h and w<=.5 and h<=.6:
                        mode='gaming_split'; region=(x,y,w,h)
            except Exception: pass
    # Wide IRL sports must keep the action, not chase the nearest face.
    # Single-speaker podcasts can use existing YuNet tracking; ambiguous groups
    # fall back to full-frame. This is not speaker diarization.
    if kind=='irl' and cls['confidence']=='high' and not visual['vertical']:
        mode='smart_crop'
    # Honor a saved source layout, without destructive crops on ambiguous footage.
    if requested in ('blurred_background','original') and mode!='gaming_split': mode=requested
    if requested in ('smart_crop','center_crop') and kind in ('podcast','irl') and cls['confidence']=='high' and not visual['vertical']:
        mode=requested
    expected=opts.get('niche','mixed')
    matched=(expected=='mixed' or (expected=='gaming' and kind in ('gaming','sports','irl','reaction')) or (expected=='podcast' and kind=='podcast'))
    words=len(re.findall(r'\b\w+\b',str(highlight.get('transcript',''))))
    reasons=[]
    if not visual['pass']: reasons.append('source visual samples insufficient')
    unknown_ok=uncategorized_full_frame_allowed(config,source,highlight.get('transcript'),cls,mode)
    if cls['confidence']=='low' and not unknown_ok: reasons.append('content type uncertain')
    if not matched and kind!='general': reasons.append('content does not match channel niche')
    if kind=='podcast' and words<20: reasons.append('insufficient speech context')
    return dict(classification=cls,source_visual=visual,layout=mode,facecam=region,review_reasons=reasons,uncategorized_full_frame=unknown_ok,uncategorized_niche=expected if unknown_ok else None)


def adjust_highlights(highlights,transcript,lo,hi):
    """Snap to nearby segment boundaries only if duration/overlap remain valid."""
    segments=transcript.get('segments',[]); starts=[]; ends=[]
    for s in segments:
        try:
            a,b=float(s['start']),float(s['end'])
            if math.isfinite(a) and math.isfinite(b) and 0<=a<b: starts.append(a); ends.append(b)
        except (KeyError,TypeError,ValueError): continue
    out=[]
    for h in highlights:
        h=dict(h); a,b=h['start'],h['end']
        aa=min(starts,key=lambda x:abs(x-a),default=a); bb=min(ends,key=lambda x:abs(x-b),default=b)
        aa=aa if abs(aa-a)<=1.5 else a; bb=bb if abs(bb-b)<=1.5 else b
        if lo<=bb-aa<=hi and not any(max(0,min(bb,p['end'])-max(aa,p['start']))/min(bb-aa,p['end']-p['start'])>.2 for p in out):
            h.update(start=aa,end=bb,duration=bb-aa)
            words=[w.get('word','').strip() for s in segments for w in s.get('words',[]) if w.get('end',0)>aa and w.get('start',0)<bb]
            if words: h['transcript']=' '.join(words)
        out.append(h)
    return out


def contextual_title(title, text, category, credit=None, limit=90):
    """Extractive source/topic titles: no invented reaction, quote or outcome."""
    source=re.sub(r'\s+',' ',str(title or '')).strip(' -|')
    source=re.sub(r'\s*[|–—]\s*(full (stream|episode)|live stream|official video).*$', '',source,flags=re.I)
    source=re.sub(r'\s*#\w+','',source).strip()
    # Use source topic and a category label, not random transcript questions.
    labels={'sports':'IRL sports moment','irl':'IRL highlight','gaming':'Gameplay highlight','podcast':'Podcast highlight','reaction':'Reaction highlight','general':'Highlight'}
    label=labels.get(category,'Highlight')
    if not source: source=str(credit or 'Video').strip()
    limit=max(20,min(100,int(limit)))
    sentences=re.findall(r'[^.!?]+[.!?]',str(text or ''))
    candidates=[]
    for sentence in sentences:
        sentence=re.sub(r'\s+',' ',sentence).strip()
        words=re.findall(r'\b[\w\']+\b',sentence)
        if re.search(r'\b(thank(s| you) for watching|till the end|like and subscribe|subscribe to|hit the bell|see you in the next)\b',sentence,re.I):
            continue
        if 4<=len(words)<=10 and 18<=len(sentence)<=55 and sentence[-1]!='?' and not re.match(r'^(yeah|okay|ok|uh|um|well|bro|like|and|but|so|i mean|alright|now)\b',sentence,re.I):
            candidates.append(sentence.rstrip('.!'))
    if category=='podcast':
        source=re.sub(r'\s*\|\s*FO\d+.*$', '',source,flags=re.I).strip()
        candidates=[s for s in candidates if not re.match(r'^(i (had|have|think|was|am|did)|because|this|that|it is|it was|you know)\b',s,re.I)]
    if category=='podcast':
        # Prefer complete standalone factual/quoted sentences to an unrelated
        # source-title prefix. Avoid context-dependent pronouns and fragments.
        candidates=[s for s in candidates if not re.match(r'^(they|he|she|we|you|it|these|those|there|when|if|then|the other)\b',s,re.I)]
        if candidates:
            phrase=max(candidates,key=lambda x:len(set(re.findall(r'\b\w{4,}\b',x.lower()))))
            if len(phrase)+2<=limit: return '“'+phrase+'”'
        # No confident standalone excerpt: use a clean source topic rather than inventing a claim.
        topic=re.split(r'\s*[|]\s*',source)[0].strip(' !-')
        if len(topic)<=limit: return topic or label
        return (topic[:limit-1].rsplit(' ',1)[0] or topic[:limit-1])+'…'
    if candidates:
        phrase=max(candidates,key=lambda x:len(set(re.findall(r'\b\w{4,}\b',x.lower()))))
        max_phrase=max(12,limit-28)
        if len(phrase)+2>max_phrase:
            phrase=(phrase[:max(1,max_phrase-3)].rsplit(' ',1)[0] or phrase[:max(1,max_phrase-3)])+'…'
        if len(phrase)+16<limit: label='“'+phrase+'”'
    elif len(source)>=12:
        if len(source)<=limit: return source
        return (source[:max(1,limit-1)].rsplit(' ',1)[0] or source[:max(1,limit-1)])+'…'
    room=max(8,limit-len(label)-3)
    if len(source)>room: source=source[:max(1,room-1)].rsplit(' ',1)[0] or source[:max(1,room-1)]; source+='…'
    out=f'{source} | {label}'
    if len(out)>limit:
        out=out[:max(1,limit-1)].rsplit(' ',1)[0]+'…'
    return out


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk)
    return h.hexdigest()


def evidence_path(path): return Path(path).with_suffix('.editing.json')


def watermark(path,asset,video,opacity=.70):
    """One additional bounded encode, no shell or arbitrary FFmpeg expressions."""
    path=Path(path); asset=Path(asset).resolve(); opacity=float(opacity)
    if not asset.is_file() or asset.suffix.lower()!='.png' or not .5<=opacity<=1: raise ValueError('Invalid PNG watermark or opacity')
    width=max(16,int(video.get('width',1080)*.105)//2*2); margin=max(8,int(video.get('width',1080)*.035))
    tmp=path.with_name(path.stem+'.watermark.tmp.mp4')
    graph=f'[1:v]scale={width}:-2,format=rgba,colorchannelmixer=aa={opacity}[wm];[0:v][wm]overlay={margin}:{margin}:eof_action=repeat[v]'
    primary=video.get('encoder','libx264')
    def encode_args(enc):
        if enc=='h264_nvenc':
            return ['-c:v','h264_nvenc','-preset',str(video.get('gpu_preset','p4')),'-cq',str(video.get('gpu_cq',21))]
        return ['-c:v','libx264','-threads','2','-preset',str(video.get('cpu_preset','fast')),'-crf',str(video.get('cpu_crf',20))]
    base_cmd=['ffmpeg','-v','error','-nostdin','-y','-i',str(path),'-i',str(asset),'-filter_complex_threads','2','-filter_complex',graph,'-map','[v]','-map','0:a:0?']
    tail_cmd=['-pix_fmt','yuv420p','-c:a','copy','-movflags','+faststart',str(tmp)]
    try:
        try:
            subprocess.run(base_cmd+encode_args(primary)+tail_cmd,check=True,timeout=900)
        except subprocess.CalledProcessError:
            if primary!='libx264':
                subprocess.run(base_cmd+encode_args('libx264')+tail_cmd,check=True,timeout=900)
            else:
                raise
        tmp.replace(path)
    finally: tmp.unlink(missing_ok=True)


def audio_quality(path):
    import numpy as np
    try:
        proc=subprocess.run(['ffmpeg','-v','error','-nostdin','-i',str(path),'-t','120','-vn','-ac','1','-ar','8000','-f','s16le','-'],capture_output=True,check=True,timeout=45)
        x=np.frombuffer(proc.stdout,dtype='<i2').astype(float)/32768
        if x.size<8000: return {'pass':False,'reason':'missing or truncated audio'}
        windows=x[:(x.size//8000)*8000].reshape(-1,8000)
        active=float(np.mean(np.sqrt(np.mean(windows*windows,axis=1))>.003))
        return {'pass':active>=.20,'active_fraction':round(active,3)}
    except Exception: return {'pass':False,'reason':'audio probe failed'}


def render(config,video_path,transcript,highlight,output_directory):
    from pipeline.creative_editor import CreativeVideoEditor
    from pipeline.creator_settings import normalize
    c=copy.deepcopy(config); decision=decide(c,video_path,highlight); source=c.get('_source_context',{})
    s=dict(c.get('creator_job') or normalize({'category':'general','layout':'blurred_background'}))
    s.update(layout=decision['layout'],captions=True); s.pop('facecam',None); s.pop('auto_facecam',None)
    if decision['facecam']: s['facecam']=decision['facecam']
    # Content must still satisfy the minimum before adding a licensed outro.
    outro,brand=s.get('outro'),s.get('brand')
    opts=c['editing_v12']
    from pipeline.music_library import select, resolve_sound_profile, resolve_edit_style, resolve_channel_handle
    sound_profile = resolve_sound_profile(c, decision)
    edit_style = resolve_edit_style(c, decision)
    channel_handle = resolve_channel_handle(c)
    track, gain, provenance = None, 0, None
    try:
        track, gain, provenance = select(c,s,decision,highlight)
    except (OSError,ValueError,KeyError,TypeError):
        decision['review_reasons'].append('background music catalogue unavailable')
    for k in ('outro','brand','music'): s.pop(k,None)
    c['creator_job']=s; c.setdefault('layout',{})['mode']=decision['layout']
    c['layout']['adaptive_caption_position']=True
    if sound_profile:
        c['layout']['sound_profile'] = sound_profile
        c['subtitles']['sound_profile'] = sound_profile
    c['layout']['edit_style'] = edit_style
    c['subtitles']['edit_style'] = edit_style
    if channel_handle:
        c['subtitles']['channel_handle'] = channel_handle
    if edit_style in ('podcast', 'mystery'):
        try:
            from pipeline.creator_tracking import track_faces_hud
            hud_pts = track_faces_hud(video_path, highlight['start'], highlight['end'] - highlight['start'], c.get('layout', {}).get('yunet_model'))
            if hud_pts:
                c['subtitles']['face_hud_points'] = hud_pts
        except Exception:
            pass
    c['subtitles'].update(position_y=1380,position_x=540,font_size=min(92,max(84,int(c['subtitles'].get('font_size',84)))))
    # Select memes before subtitle rendering so callouts suppress during active meme windows.
    clip_dur_est = float(highlight.get('duration') or (float(highlight['end']) - float(highlight['start'])))
    meme_cues=[]
    try:
        from pipeline.meme_library import select_memes
        meme_cues=select_memes(c,highlight,transcript,clip_dur_est)
    except Exception:
        meme_cues=[]
    if meme_cues:
        c['subtitles']['meme_windows'] = [(m['at'], m['at'] + m['duration']) for m in meme_cues]
    asset=opts.get('watermark')
    if asset:
        try:
            asset=Path(asset).resolve(); opacity=float(opts.get('watermark_opacity',.70))
            if not asset.is_file() or asset.suffix.lower()!='.png' or not .5<=opacity<=1: raise ValueError('Invalid watermark')
            from PIL import Image
            with Image.open(asset) as im: im.verify()
            c['_inline_watermark']={'path':str(asset),'opacity':opacity}
        except (ImportError,OSError,ValueError,TypeError):
            decision['review_reasons'].append('watermark rendering failed')
    # Background is blurred anyway: filter at reduced resolution, then scale up.
    c['layout']['fast_background']=True
    result=CreativeVideoEditor(c).render_clip(video_path,transcript,highlight,output_directory)
    canonical=canonical_layout(result['layout'])
    if decision.get('uncategorized_full_frame') and canonical not in ('original','blurred_background'):
        decision['uncategorized_full_frame']=False
        decision['review_reasons'].append('content type uncertain')
    try: output_visual=sample_quality(result['video'],0,result['duration'],layout=canonical)
    except Exception: output_visual={'pass':False}
    if not output_visual.get('pass'): decision['review_reasons'].append('rendered visual samples insufficient')
    # Check source speech/audio before music so a music bed cannot mask silence.
    audio=audio_quality(result['video'])
    if not audio.get('pass'): decision['review_reasons'].append('rendered audio mostly silent or unreadable')
    music={'applied':False}
    sfx_cues=[]
    try:
        from pipeline.sfx_library import select_cues
        sfx_cues=select_cues(c,highlight,transcript,result.get('duration',highlight['end']-highlight['start']))
    except Exception:
        sfx_cues=[]
    sfx_meta={'applied':False,'count':0}
    meme_meta={'applied':False,'count':0}
    branding={'applied':False}
    outro_valid=None
    outro_duration=0.0
    if outro or brand:
        from pipeline.creative_editor import probe_duration
        try:
            if not outro:
                from pipeline.creator_brand import build_outro
                directory=Path(output_directory)/'brand'; directory.mkdir(parents=True,exist_ok=True)
                outro=str(build_outro(Path(brand),directory,c['video']))
            outro_duration=probe_duration(outro)
            if not .1<=outro_duration<=10: raise ValueError('Invalid outro duration')
            outro_valid=str(outro)
        except Exception:
            decision['review_reasons'].append('configured outro rendering failed')
            outro_valid=None

    if (audio.get('pass') and (track or sfx_cues or meme_cues)) or outro_valid:
        from pipeline.creative_editor import finish,probe_duration
        path=Path(result['video']); temp=path.with_name(path.stem+'.finish.tmp.mp4')
        try:
            mix_cfg={}
            gain=float(gain) if track else 0.0
            if audio.get('pass'):
                if track and (not Path(track).is_file() or not 0<=gain<=.3):
                    decision['review_reasons'].append('background music asset invalid')
                    track=None
                if track and gain>0:
                    mix_cfg['music']=str(track); mix_cfg['music_volume']=gain
                if sfx_cues:
                    mix_cfg['sfx']=sfx_cues
                if meme_cues:
                    mix_cfg['memes']=meme_cues
                    mix_cfg['meme_position'] = (
                        'lower' if canonical == 'gaming_split'
                        else 'corner' if canonical in ('smart_crop', 'center_crop')
                        else 'top'
                    )
            if outro_valid:
                mix_cfg['outro']=outro_valid
                content_duration=probe_duration(path)
            if mix_cfg:
                try:
                    finish(path,temp,mix_cfg,c['video'])
                except Exception:
                    # If combined render failed due to outro or music, isolate safely without double polish
                    if outro_valid and len(mix_cfg)>1:
                        fallback_cfg={k:v for k,v in mix_cfg.items() if k!='outro'}
                        if fallback_cfg:
                            try:
                                finish(path,temp,fallback_cfg,c['video'])
                                decision['review_reasons'].append('configured outro rendering failed')
                                outro_valid=None
                            except Exception:
                                if track: decision['review_reasons'].append('background music rendering failed')
                                raise
                        else:
                            raise
                    else:
                        if outro_valid and 'outro' in mix_cfg and len(mix_cfg)==1:
                            decision['review_reasons'].append('configured outro rendering failed')
                            outro_valid=None
                        elif track:
                            decision['review_reasons'].append('background music rendering failed')
                        temp.unlink(missing_ok=True)
                        mix_cfg={}
                if mix_cfg and temp.is_file():
                    if outro_valid:
                        final_duration=probe_duration(temp)
                        if abs(final_duration-content_duration-outro_duration)>.5:
                            decision['review_reasons'].append('configured outro rendering failed')
                            temp.unlink(missing_ok=True)
                            outro_valid=None
                        else:
                            from pipeline.automation_policy import verify_media
                            if c.get('_automation_clip_range'):
                                lo,hi=c['_automation_clip_range']; verify_media(temp,lo,hi+10,vertical=True)
                            temp.replace(path)
                            result['rendered_duration']=final_duration
                            branding={'applied':True,'asset':Path(outro_valid).name,'duration':outro_duration}
                    else:
                        temp.replace(path)
                    if path.is_file() and temp.exists() is False:
                        if 'music' in mix_cfg:
                            music={'applied':True,'track':Path(track).name,'gain':gain,'ducking':True}
                            if provenance: music['provenance']=provenance
                        if 'sfx' in mix_cfg:
                            sfx_meta={'applied':True,'count':len(sfx_cues)}
                        if 'memes' in mix_cfg:
                            meme_meta={'applied':True,'count':len(meme_cues),'items':[m['name'] for m in meme_cues]}
        except Exception:
            if track and 'background music rendering failed' not in decision['review_reasons']:
                decision['review_reasons'].append('background music rendering failed')
        finally:
            temp.unlink(missing_ok=True)
    if opts.get('require_manual_review') is True: decision['review_reasons'].append('manual review configured')
    evidence=dict(version=EVIDENCE_VERSION,channel=c.get('publishing',{}).get('channel_id','default'),source_url=source.get('url'),sha256=digest(result['video']),decision=decision,output_visual=output_visual,output_audio=audio,music=music,sfx=sfx_meta,memes=meme_meta,branding=branding,actual_layout=canonical,rendered_layout=result['layout'],passed=not decision['review_reasons'])
    path=evidence_path(result['video']); tmp=path.with_suffix('.tmp'); tmp.write_text(json.dumps(evidence,indent=2),encoding='utf-8'); tmp.replace(path)
    result['editing_evidence']=evidence; return result


def record_render_evidence(config, result, source_url=None):
    """Validate an already-rendered clip and write genuine .editing.json sidecar evidence."""
    opts=config.get('editing_v12',{})
    creator=config.get('creator_job',{})
    out=Path(result['video'])
    duration=float(result.get('rendered_duration') or result['duration'])
    canonical=canonical_layout(result.get('layout'))
    reasons=[]
    try: output_visual=sample_quality(out,0,duration,layout=canonical)
    except Exception: output_visual={'pass':False}
    if not output_visual.get('pass') or not output_visual.get('vertical'):
        reasons.append('rendered visual samples insufficient')
    audio=audio_quality(out)
    if not audio.get('pass'):
        reasons.append('rendered audio mostly silent or unreadable')
    if canonical not in ('blurred_background','original','smart_crop','center_crop','gaming_split'):
        reasons.append('unsupported rendered layout')
    if opts.get('require_manual_review') is True:
        reasons.append('manual review configured')
    decision={
        'source':'creator_studio',
        'requested_layout':creator.get('layout',canonical),
        'layout':canonical,
        'classification':{'category':result.get('category') or creator.get('category','general'),'confidence':'explicit','reason':'creator studio configuration'},
        'review_reasons':reasons,
    }
    evidence=dict(
        version=EVIDENCE_VERSION,
        channel=config.get('publishing',{}).get('channel_id','default'),
        source_url=source_url,
        sha256=digest(out),
        decision=decision,
        output_visual=output_visual,
        output_audio=audio,
        music={'applied':bool(creator.get('music')) and not creator.get('music_disabled')},
        branding={'applied':bool(creator.get('outro') or creator.get('brand'))},
        actual_layout=canonical,
        rendered_layout=result.get('layout'),
        passed=not reasons,
    )
    path=evidence_path(out); tmp=path.with_suffix('.tmp'); tmp.write_text(json.dumps(evidence,indent=2),encoding='utf-8'); tmp.replace(path)
    result['editing_evidence']=evidence
    return evidence


def eligible(config,clip):
    """Fail closed for automatic upload (including legacy interrupted sessions)."""
    opts=config.get('editing_v12',{})
    if opts.get('enabled') is not True: return True
    if opts.get('pause_uploads',True): return False
    try:
        path=Path(clip['video_path']); evidence=json.loads(evidence_path(path).read_text(encoding='utf-8'))
        if evidence.get('decision',{}).get('uncategorized_full_frame') and not evidence.get('human_reviewed'):
            if (not uncategorized_policy_enabled(config) or canonical_layout(evidence.get('actual_layout')) not in ('original','blurred_background')
                    or evidence['decision'].get('uncategorized_niche')!=opts.get('niche','mixed')):
                return False
        if not clip.get('source_url'):
            from pipeline.publishing_authorization import PublishingAuthorization
            if evidence.get('local_human_review') is not True or not PublishingAuthorization(config).verify(clip)[0]: return False
        return (evidence.get('version')==EVIDENCE_VERSION and evidence.get('passed') is True
                and evidence.get('channel')==clip.get('channel_id',config.get('publishing',{}).get('channel_id','default'))
                and (evidence.get('source_url')==clip.get('source_url') or (not evidence.get('source_url') and not clip.get('source_url')))
                and evidence.get('sha256')==clip.get('video_hash',evidence.get('sha256'))==digest(path))
    except (OSError,ValueError,TypeError,KeyError): return False


def review_evidence(config,clip):
    """Explicit human review can resolve uncertainty, not a technical or niche failure."""
    if clip.get('status')!='pending_review' or clip.get('attempts') or clip.get('youtube_video_id'): raise ValueError('Only unattempted review items may be accepted')
    path=Path(clip['video_path']); side=evidence_path(path)
    e=json.loads(side.read_text(encoding='utf-8'))
    if e.get('version')!=EVIDENCE_VERSION or e.get('sha256')!=clip.get('video_hash') or digest(path)!=clip.get('video_hash') or e.get('channel')!=clip.get('channel_id') or e.get('source_url')!=clip.get('source_url'): raise ValueError('Missing or mismatched editing evidence')
    reasons=set(e['decision']['review_reasons'])
    if reasons-{'content type uncertain','manual review configured'}: raise ValueError('Technical or niche issue requires regeneration')
    e['passed']=True; e['human_reviewed']=True
    tmp=side.with_suffix('.tmp'); tmp.write_text(json.dumps(e,indent=2),encoding='utf-8'); tmp.replace(side)
    return True
