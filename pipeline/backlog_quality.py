"""Revalidate existing exact-hash renders; never clear technical failures blindly."""
import json
import logging
import math
import re
import time
import uuid
from pathlib import Path

from pipeline.intelligent_editing import (eligible, evidence_path, digest, sample_quality,
    audio_quality, source_classification, EVIDENCE_VERSION, uncategorized_full_frame_allowed, uncategorized_policy_enabled)
from pipeline.automation_policy import limits, verify_media
from pipeline.publishing_authorization import PublishingAuthorization
from pipeline.processing_queue import ProcessingQueue

RECOVERABLE={'source visual samples insufficient','rendered visual samples insufficient',
             'content type uncertain','manual review configured'}


def _bounded_json(work, value, max_size):
    """Read only an ordinary, contained report/checkpoint file."""
    from pipeline.workspace_auth import inside
    path=inside(work,value)
    if not path.is_file() or path.stat().st_size>max_size: raise ValueError('Unavailable bounded report')
    return json.loads(path.read_text(encoding='utf-8')),path


def _same_interval(item, rendered):
    try:
        a,b=float(item['start']),float(item['end']); x,y=float(rendered['start']),float(rendered['end'])
        return all(math.isfinite(v) for v in (a,b,x,y)) and 0<=a<b and abs(a-x)<=.05 and abs(b-y)<=.05
    except (KeyError,TypeError,ValueError,OverflowError):return False


def review_transcript(config,clip,job,report,rendered):
    """Recover words from exact completed job metadata, or its hashed checkpoint.

    An unavailable or ambiguous transcript returns empty evidence, never a guessed
    title, another clip's text or a transcript from a different attempt.
    """
    from pipeline.workspace_auth import inside,no_links
    try:
        result=job.get('result') or {}
        if job.get('status')!='completed' or not job.get('metadata_verified') or report.get('source_url')!=clip.get('source_url'):return ''
        workspace=no_links(Path(config['processing']['workspace_directory']))
        work=inside(workspace,result['workspace'])
        if not work.is_dir():return ''
        target=inside(work,rendered['video'])
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return ''
    try:
        items,_=_bounded_json(work,report['publishing_metadata_path'],16*1024**2)
        matches=[]
        if isinstance(items,list):
            for item in items:
                if not isinstance(item,dict) or item.get('source_url')!=clip.get('source_url') or not _same_interval(item,rendered):continue
                try:
                    if inside(work,item['video_path'])==target:matches.append(item)
                except (OSError,ValueError,KeyError,TypeError):continue
        if len(matches)==1 and isinstance(matches[0].get('transcript'),str) and matches[0]['transcript'].strip():
            return matches[0]['transcript'][:20000]
        if len(matches)>1:return ''
    except (OSError,ValueError,TypeError,KeyError,AttributeError):pass
    try:
        source,_=_bounded_json(work,'source_checkpoint.json',16384)
        checkpoint,_=_bounded_json(work,'transcript_checkpoint.json',65536)
        meta=result['source_metadata']; video_id=job['video_id']
        a,b=float(rendered['start']),float(rendered['end'])
        duration=float(source['duration'])
        if not all(math.isfinite(v) for v in (a,b,duration)) or not 0<=a<b<=duration+0.05:return ''
        if (source.get('version')!=1 or checkpoint.get('version')!=1 or source.get('video_id')!=video_id or
            meta.get('video_id')!=video_id or not meta.get('channel_id') or meta['channel_id']!=source.get('channel_id') or
            meta.get('video_url')!=clip.get('source_url') or abs(float(meta['duration_seconds'])-duration)>2 or
            not re.fullmatch(r'[a-f0-9]{64}',source.get('sha256','')) or checkpoint.get('source_hash')!=source['sha256']):return ''
        raw=inside(work,source['relative'])
        if not raw.is_relative_to(work/'raw'):return ''
        path=inside(work,checkpoint['relative'])
        if not path.is_relative_to(work/'transcripts') or path.suffix!='.json' or not path.is_file() or path.stat().st_size>64*1024**2:return ''
        data=path.read_bytes()
        import hashlib
        if hashlib.sha256(data).hexdigest()!=checkpoint.get('sha256'):return ''
        obj=json.loads(data)
        if not math.isfinite(float(obj['duration'])) or abs(float(obj['duration'])-duration)>5 or not isinstance(obj['segments'],list):return ''
        words=[]; chars=0
        for seg in obj['segments']:
            if not isinstance(seg,dict):continue
            candidates=seg.get('words') or [{'start':seg.get('start'),'end':seg.get('end'),'word':seg.get('text','')}]
            if not isinstance(candidates,list):continue
            for w in candidates:
                try:
                    lo,hi=float(w['start']),float(w['end']); word=w['word']
                    if not (math.isfinite(lo) and math.isfinite(hi) and a<=lo<hi<=b and isinstance(word,str)):continue
                    word=word.strip()
                    if word:words.append(word[:1000]);chars+=len(words[-1])+1
                    if chars>=20000:return ' '.join(words)[:20000]
                except (KeyError,TypeError,ValueError,OverflowError):continue
        return ' '.join(words)[:20000]
    except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):return ''


def revalidate(config,clip,human=False):
    if clip.get('status')!='pending_review' or clip.get('attempts') or clip.get('youtube_video_id'):
        raise ValueError('Only unattempted pending clips can be rechecked.')
    cfg=dict(config,editing_v12=dict(config.get('editing_v12',{}),pause_uploads=False))
    auth=PublishingAuthorization(config)
    allowed,reason=auth.verify(clip)
    if not allowed: raise ValueError(reason)
    if clip.get('channel_id')!=config.get('publishing',{}).get('channel_id','default'):
        raise ValueError('Wrong channel profile.')
    path=Path(clip['video_path']).resolve(); side=evidence_path(path)
    if eligible(cfg,clip):
        lo,hi=limits(config)
        try:
            if json.loads(side.read_text(encoding='utf-8')).get('decision',{}).get('source')=='creator_studio':
                lo,hi=1,120
        except (OSError,ValueError,TypeError):
            pass
        verify_media(clip['video_path'],lo,hi+10,vertical=True)
        return True
    if not side.is_file() and not clip.get('source_url'):
        if not human: raise ValueError('Preview the authorized local clip and use Accept local clip after preview.')
        if digest(path)!=clip.get('video_hash'): raise ValueError('Local clip hash changed; regenerate.')
        lo,hi=limits(config)
        duration=verify_media(path,lo,hi+10,vertical=True)
        audio=audio_quality(path); visual=sample_quality(path,0,duration)
        if not audio.get('pass') or not visual.get('pass') or not visual.get('vertical'):
            raise ValueError('Local clip failed real audio/visual validation; regenerate.')
        e=dict(version=EVIDENCE_VERSION,channel=clip['channel_id'],source_url=None,sha256=clip['video_hash'],
               local_human_review=True,passed=True,actual_layout='manual local',output_audio=audio,output_visual=visual,
               decision={'review_reasons':[]})
        temp=side.with_name(side.name+'.'+uuid.uuid4().hex+'.tmp')
        try: temp.write_text(json.dumps(e,indent=2),encoding='utf-8');temp.replace(side)
        finally:temp.unlink(missing_ok=True)
        return True
    try: e=json.loads(side.read_text(encoding='utf-8'))
    except (OSError,ValueError): raise ValueError('No reliable editing evidence; regenerate this legacy clip.')
    if (e.get('version')!=EVIDENCE_VERSION or e.get('sha256')!=clip['video_hash'] or
        digest(path)!=clip['video_hash'] or e.get('channel')!=clip['channel_id'] or
        e.get('source_url')!=clip['source_url']): raise ValueError('Editing evidence or media hash mismatch; regenerate.')
    decision=e['decision']; reasons=set(decision['review_reasons'])
    if (decision.get('uncategorized_full_frame') and not human and
            (not uncategorized_policy_enabled(config) or decision.get('uncategorized_niche')!=config.get('editing_v12',{}).get('niche','mixed'))):
        raise ValueError('Uncategorized full-frame policy or niche changed; preview required.')
    if reasons-RECOVERABLE: raise ValueError('Unresolved editing issue: '+', '.join(sorted(reasons-RECOVERABLE)))
    if config.get('editing_v12',{}).get('require_manual_review') and not human:
        raise ValueError('Manual review configured.')
    if 'manual review configured' in reasons and not human: raise ValueError('Manual review configured.')
    from pipeline.intelligent_editing import canonical_layout
    layout=canonical_layout(e.get('actual_layout'))
    if layout not in ('blurred_background','original','smart_crop','center_crop','gaming_split'):
        raise ValueError('Unknown editing layout.')
    # Only conservative full-frame layouts can be revalidated automatically when
    # original classification was uncertain. Never retroactively trust a split;
    # human review may approve a clean configured render when framing wasn't uncertain.
    framing_reasons=reasons-({'manual review configured'} if human else set())
    if framing_reasons and layout not in ('blurred_background','original'):
        raise ValueError('Cropped/split render needs regeneration with verified framing.')
    if decision.get('source')=='creator_studio':
        if not clip.get('source_url'):
            if not human and e.get('local_human_review') is not True:
                raise ValueError('Preview the authorized local clip and use Accept local clip after preview.')
            if not PublishingAuthorization(config).verify(clip)[0]:
                raise ValueError('Local source authorization missing or invalid.')
            lo,hi=1,120
        else:
            video_id=auth.extract_video_id(clip['source_url']); registered=auth.registry.get_video(video_id,'youtube')
            if not registered: raise ValueError('Video source registration missing.')
            source=next((s for s in auth.manager.load() if s.id==registered['source_id']), None)
            if source is None: raise ValueError('Registered source channel missing.')
            creator_clips=(Path(config.get('pipeline',{}).get('paths',{}).get('clips','output/clips')).resolve()/'creator')
            if not path.is_relative_to(creator_clips):
                raise ValueError('Creator Studio clip is outside the isolated creator workspace.')
            lo,hi=1,120
        duration=verify_media(path,lo,hi+10,vertical=True)
        audio=audio_quality(path); visual=sample_quality(path,0,duration,layout=layout)
        if not audio.get('pass') or not visual.get('pass') or not visual.get('vertical'):
            raise ValueError('Creator Studio clip failed real audio/visual validation; regenerate.')
        e.update(passed=True,output_audio=audio,output_visual=visual,revalidated_v13=True,human_reviewed=bool(human))
        if not clip.get('source_url'):
            e['local_human_review']=True
        e['prior_review_reasons']=sorted(reasons)
        decision.update(review_reasons=[])
        tmp=side.with_name(side.name+'.'+uuid.uuid4().hex+'.tmp')
        try: tmp.write_text(json.dumps(e,indent=2),encoding='utf-8'); tmp.replace(side)
        finally: tmp.unlink(missing_ok=True)
        return True
    video_id=auth.extract_video_id(clip['source_url']); registered=auth.registry.get_video(video_id,'youtube')
    if not registered: raise ValueError('Video source registration missing.')
    source=next((s for s in auth.manager.load() if s.id==registered['source_id']), None)
    if source is None: raise ValueError('Registered source channel missing.')
    p=config.get('processing',{}); job=ProcessingQueue(p.get('database_path','database/processing_queue.db')).get_job_by_video(video_id)
    report=((job or {}).get('result') or {}).get('report') or {}
    if not job or job.get('status')!='completed' or not job.get('metadata_verified') or report.get('source_url')!=clip['source_url']:
        raise ValueError('Verified completed source report unavailable.')
    rendered=next((x for x in report.get('clips',[]) if Path(x['video']).resolve()==path),None)
    if not rendered:
        from pipeline.replacement_provenance import resolve_replacement
        rendered=resolve_replacement(config,clip,job,report)
    if not rendered: raise ValueError('Clip is not in the verified source report or a validated replacement link.')
    lo,hi=limits(config,source.id)
    duration=verify_media(path,lo,hi+10,vertical=True)
    if not e.get('output_audio',{}).get('pass') or not audio_quality(path).get('pass'):
        raise ValueError('Audio checks failed; regenerate this clip.')
    visual=sample_quality(path,0,duration,layout=layout)
    if not visual.get('pass') or not visual.get('vertical'):
        raise ValueError(f"Rendered visual verification failed: {visual.get('readable',0)}/{visual.get('samples',8)} readable, {visual.get('usable',0)} usable; review or regenerate this clip.")
    original=Path(report.get('input_video','')).resolve()
    workspace=Path(p.get('workspace_directory','data/processing')).resolve()
    source_visual=decision.get('source_visual',{})
    if 'source visual samples insufficient' in reasons:
        if original.is_relative_to(workspace) and original.is_file():
            source_visual=sample_quality(original,float(rendered['start']),float(rendered['end'])-float(rendered['start']))
            if not source_visual.get('pass'): raise ValueError('Original source frames still fail visual verification.')
        elif not human: raise ValueError('Original media unavailable; explicit preview required.')
    cls=decision.get('classification',{})
    unknown_ok=False
    if 'content type uncertain' in reasons:
        # Recover the actual verified report's transcript instead of classifying
        # every old clip from its source title alone. No relaxation of niche gates.
        text=review_transcript(config,clip,job,report,rendered)
        context={'title':job['title'],'url':clip['source_url'],'category':source.category,'verified_category':source.category}
        cls=source_classification(config,context,text)
        # A previously recorded explicit conflict is never cleared by a weaker
        # reconstruction of the transcript. Real technical checks ran above.
        unknown_ok=(decision.get('classification',{}).get('reason') not in ('conflicting title cues','mixed gameplay/IRL cues')
                    and uncategorized_full_frame_allowed(config,context,text,cls,layout))
        if cls.get('confidence')=='low' and not human and not unknown_ok: raise ValueError('Content remains uncertain; preview required.')
        if cls.get('category')=='podcast' and float(clip.get('duration') or 0)<30: raise ValueError('Insufficient podcast duration.')
    expected=config.get('editing_v12',{}).get('niche','mixed'); kind=cls.get('category')
    if kind not in (None,'general') and expected!='mixed' and not (expected=='podcast' and kind=='podcast' or expected=='gaming' and kind in ('gaming','sports','irl','reaction')):
        raise ValueError('Content does not match channel niche.')
    e.update(passed=True,output_visual=visual,revalidated_v13=True,human_reviewed=bool(human))
    e['prior_review_reasons']=sorted(reasons)
    decision.update(classification=cls,source_visual=source_visual,review_reasons=[],uncategorized_full_frame=unknown_ok or bool(decision.get('uncategorized_full_frame')))
    if unknown_ok: decision['uncategorized_niche']=expected
    tmp=side.with_name(side.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        tmp.write_text(json.dumps(e,indent=2),encoding='utf-8'); tmp.replace(side)
    finally: tmp.unlink(missing_ok=True)
    return True


# Bounded retry cache only in process; new render/evidence changes invalidate it.
_attempted={}
def promote_pending(config,queue,recovery,logger=None,*,max_probes=2,outcomes=None):
    if type(max_probes) is not int or not 1<=max_probes<=100: raise ValueError("Invalid review batch size")
    def note(clip,reason):
        if outcomes is not None: outcomes[clip["id"]]=reason
    if config.get('automation_policy',{}).get('mode') not in ('automatic_public','automatic_private') or config.get('editing_v12',{}).get('enabled') is not True or config.get('automation_policy',{}).get('enabled') is False or config['editing_v12'].get('require_manual_review'):
        return 0
    logger=logger or logging.getLogger(__name__); count=0; probes=0
    from pipeline.duplicate_intelligence import DuplicateIndex
    index=DuplicateIndex(queue.database_path) if config.get('duplicates',{}).get('enabled') is True else None
    clips=queue.get_clips(status='pending_review')
    dbkey=str(Path(queue.database_path).resolve())
    def cache_key(clip):return (dbkey,clip['id'],clip['video_hash'])
    live_keys={cache_key(clip) for clip in clips}
    for k in list(_attempted):
        if k[0]==dbkey and k not in live_keys:_attempted.pop(k,None)
    # Never let the oldest ambiguous renders consume every two-probe cycle.
    clips.sort(key=lambda clip: _attempted.get(cache_key(clip),(None,float('-inf')))[1])
    for clip in clips:
        if clip['channel_id']!=config.get('publishing',{}).get('channel_id','default') or clip.get('attempts') or recovery.get_state(clip['id']):
            note(clip,'protected_upload_or_foreign');continue
        side=evidence_path(clip['video_path'])
        try: stamp=side.stat().st_mtime_ns
        except OSError: stamp=None
        key=cache_key(clip)
        cached=_attempted.get(key)
        if cached and cached[0]==stamp and time.monotonic()-cached[1]<900:
            note(clip,'missing_editing_evidence' if stamp is None else 'review_cooldown');continue
        if stamp is None:
            note(clip,"missing_editing_evidence")
            _attempted[key]=(stamp,time.monotonic())
            logger.info('Clip %s still held: No reliable editing evidence; regenerate this legacy clip.',clip['id'])
            continue
        if probes>=max_probes:
            note(clip,'review_budget_deferred');continue
        probes+=1
        try:
            revalidate(config,clip)
            if index is not None:
                assessment=index.inspect(clip)
                if assessment['matches'] and not assessment['reviewed']:
                    raise ValueError('Duplicate review required.')
            if recovery.get_state(clip['id']):
                note(clip,'protected_upload_or_foreign');continue
            if queue.approve_clip(clip['id']):
                _attempted.pop(key,None)
                count+=1; note(clip,"approved"); logger.info('Existing clip %s revalidated and approved',clip['id'])
            else:
                _attempted[key]=(stamp,time.monotonic());note(clip,'queue_state_changed')
        except (ValueError,OSError,KeyError,RuntimeError,TypeError,AttributeError) as exc:
            try: stamp=side.stat().st_mtime_ns
            except OSError: stamp=None
            _attempted[key]=(stamp,time.monotonic())
            # A count-only report must never include private paths, titles or tokens.
            reason=str(exc)
            note(clip,"duplicate_review" if reason=="Duplicate review required." else "uncertain_content" if reason=="Content remains uncertain; preview required." else "quality_or_authorization_hold")
            logger.info('Clip %s still held: %s',clip['id'],str(exc)[:220])
    return count
