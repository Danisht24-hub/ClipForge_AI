"""Revalidate existing exact-hash renders; never clear technical failures blindly."""
import json
import logging
import time
import uuid
from pathlib import Path

from pipeline.intelligent_editing import (eligible, evidence_path, digest, sample_quality,
    audio_quality, source_classification, EVIDENCE_VERSION)
from pipeline.automation_policy import limits, verify_media
from pipeline.publishing_authorization import PublishingAuthorization
from pipeline.processing_queue import ProcessingQueue

RECOVERABLE={'source visual samples insufficient','rendered visual samples insufficient',
             'content type uncertain','manual review configured'}


def revalidate(config,clip,human=False):
    if clip.get('status')!='pending_review' or clip.get('attempts') or clip.get('youtube_video_id'):
        raise ValueError('Only unattempted pending clips can be rechecked.')
    cfg=dict(config,editing_v12=dict(config.get('editing_v12',{}),pause_uploads=False))
    auth=PublishingAuthorization(config)
    allowed,reason=auth.verify(clip)
    if not allowed: raise ValueError(reason)
    if clip.get('channel_id')!=config.get('publishing',{}).get('channel_id','default'):
        raise ValueError('Wrong channel profile.')
    if eligible(cfg,clip):
        lo,hi=limits(config)
        verify_media(clip['video_path'],lo,hi+10,vertical=True)
        return True
    path=Path(clip['video_path']).resolve(); side=evidence_path(path)
    try: e=json.loads(side.read_text(encoding='utf-8'))
    except (OSError,ValueError): raise ValueError('No reliable editing evidence; regenerate this legacy clip.')
    if (e.get('version')!=EVIDENCE_VERSION or e.get('sha256')!=clip['video_hash'] or
        digest(path)!=clip['video_hash'] or e.get('channel')!=clip['channel_id'] or
        e.get('source_url')!=clip['source_url']): raise ValueError('Editing evidence or media hash mismatch; regenerate.')
    decision=e['decision']; reasons=set(decision['review_reasons'])
    if reasons-RECOVERABLE: raise ValueError('Unresolved editing issue: '+', '.join(sorted(reasons-RECOVERABLE)))
    if config.get('editing_v12',{}).get('require_manual_review') and not human:
        raise ValueError('Manual review configured.')
    if 'manual review configured' in reasons and not human: raise ValueError('Manual review configured.')
    if e.get('actual_layout') not in ('blurred_background','original','smart_crop','gaming_split'):
        raise ValueError('Unknown editing layout.')
    # Only conservative full-frame layouts can be revalidated automatically when
    # original classification was uncertain. Never retroactively trust a split.
    if reasons and e['actual_layout'] not in ('blurred_background','original'):
        raise ValueError('Cropped/split render needs regeneration with verified framing.')
    video_id=auth.extract_video_id(clip['source_url']); registered=auth.registry.get_video(video_id,'youtube')
    source=next(s for s in auth.manager.load() if s.id==registered['source_id'])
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
    visual=sample_quality(path,0,duration,layout=e['actual_layout'])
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
    if 'content type uncertain' in reasons:
        # Recover the actual verified report's transcript instead of classifying
        # every old clip from its source title alone. No relaxation of niche gates.
        text=''
        try:
            report_file=Path(report.get('publishing_metadata_path') or '').resolve()
            job_workspace=Path((job.get('result') or {})['workspace']).resolve()
            if job_workspace.is_relative_to(workspace) and report_file.is_relative_to(job_workspace) and report_file.is_file() and report_file.stat().st_size<=16*1024**2:
                items=json.loads(report_file.read_text(encoding='utf-8'))
                matching=next((x for x in items if Path(x['video_path']).resolve()==Path(rendered['video']).resolve() and x.get('source_url')==clip['source_url']),None)
                if matching: text=str(matching.get('transcript') or '')[:20000]
        except (OSError,ValueError,TypeError,KeyError,AttributeError): pass
        cls=source_classification(config,{'title':job['title'],'category':source.category,'verified_category':source.category},text)
        if cls.get('confidence')=='low' and not human: raise ValueError('Content remains uncertain; preview required.')
        if cls.get('category')=='podcast' and float(clip.get('duration') or 0)<30: raise ValueError('Insufficient podcast duration.')
    expected=config.get('editing_v12',{}).get('niche','mixed'); kind=cls.get('category')
    if kind not in (None,'general') and expected!='mixed' and not (expected=='podcast' and kind=='podcast' or expected=='gaming' and kind in ('gaming','sports','irl','reaction')):
        raise ValueError('Content does not match channel niche.')
    e.update(passed=True,output_visual=visual,revalidated_v13=True,human_reviewed=bool(human))
    e['prior_review_reasons']=sorted(reasons)
    decision.update(classification=cls,source_visual=source_visual,review_reasons=[])
    tmp=side.with_name(side.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        tmp.write_text(json.dumps(e,indent=2),encoding='utf-8'); tmp.replace(side)
    finally: tmp.unlink(missing_ok=True)
    return True


# Bounded retry cache only in process; new render/evidence changes invalidate it.
_attempted={}
def promote_pending(config,queue,recovery,logger=None):
    if config.get('automation_policy',{}).get('mode') not in ('automatic_public','automatic_private') or config.get('editing_v12',{}).get('enabled') is not True or config.get('automation_policy',{}).get('enabled') is False or config['editing_v12'].get('require_manual_review'):
        return 0
    logger=logger or logging.getLogger(__name__); count=0; probes=0
    from pipeline.duplicate_intelligence import DuplicateIndex
    index=DuplicateIndex(queue.database_path) if config.get('duplicates',{}).get('enabled') is True else None
    for clip in queue.get_clips(status='pending_review'):
        if clip['channel_id']!=config.get('publishing',{}).get('channel_id','default') or clip.get('attempts') or recovery.get_state(clip['id']): continue
        side=evidence_path(clip['video_path'])
        try: stamp=side.stat().st_mtime_ns
        except OSError: stamp=None
        key=(str(queue.database_path),clip['id'],clip['video_hash'])
        cached=_attempted.get(key)
        if cached and cached[0]==stamp and time.monotonic()-cached[1]<900: continue
        if stamp is None:
            _attempted[key]=(stamp,time.monotonic())
            logger.info('Clip %s still held: No reliable editing evidence; regenerate this legacy clip.',clip['id'])
            continue
        if probes>=2: break
        probes+=1
        try:
            revalidate(config,clip)
            if index is not None:
                assessment=index.inspect(clip)
                if assessment['matches'] and not assessment['reviewed']:
                    raise ValueError('Duplicate review required.')
            if recovery.get_state(clip['id']): continue
            if queue.approve_clip(clip['id']):
                count+=1; logger.info('Existing clip %s revalidated and approved',clip['id'])
        except (ValueError,OSError,KeyError,RuntimeError,TypeError,AttributeError) as exc:
            try: stamp=side.stat().st_mtime_ns
            except OSError: stamp=None
            _attempted[key]=(stamp,time.monotonic())
            logger.info('Clip %s still held: %s',clip['id'],str(exc)[:220])
    return count
