"""Non-destructively re-render eligible held clips using retained authorized job media."""
import argparse
import json
import sys
import uuid
from contextlib import ExitStack
from pathlib import Path
import yaml
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT))
from pipeline.application_lock import ApplicationLock
from pipeline.processing_queue import ProcessingQueue
from pipeline.publishing_queue import PublishingQueue
from pipeline.publishing_authorization import PublishingAuthorization
from pipeline.duplicate_intelligence import index_registered_metadata
from pipeline.automation_policy import limits,verify_media,valid_highlight
from pipeline.intelligent_editing import render,contextual_title
from pipeline.metadata_generator import MetadataGenerator


def candidates(config,queue_id=None):
    pub=config['publishing']; proc=config['processing']; channel=pub.get('channel_id','default'); queue=PublishingQueue(pub['database_path']); jobs=ProcessingQueue(proc['database_path'])
    by_path={}
    for j in jobs.get_jobs(status='completed',limit=10000):
        result=j.get('result') or {}; report=result.get('report') or {}; work=Path(result.get('workspace') or '.').resolve()
        if not work.is_relative_to(Path(proc['workspace_directory']).resolve()): continue
        for c in report.get('clips',[]):
            p=Path(c['video']).resolve()
            if p.is_relative_to(work/'clips'): by_path[str(p)]=(j,result,c,work)
    for clip in queue.get_clips('pending_review'):
        if clip['channel_id']!=channel or clip.get('attempts') or clip.get('youtube_video_id') or (queue_id is not None and clip['id']!=queue_id): continue
        with queue.connect() as db:
            exists=db.execute("SELECT 1 FROM sqlite_master WHERE name='upload_recovery'").fetchone()
            if exists and db.execute('SELECT 1 FROM upload_recovery WHERE queue_id=?',(clip['id'],)).fetchone(): continue
        if Path(clip['video_path']).with_suffix('.editing.json').is_file(): continue
        existing=Path(proc['workspace_directory']).resolve()/'regenerated'
        if any((x/'replacement.json').is_file() for x in existing.glob(f"q{clip['id']}-*")): continue
        match=by_path.get(str(Path(clip['video_path']).resolve()))
        if not match: yield clip,None,'No retained processing manifest'; continue
        j,result,c,work=match
        raw=[p for p in (work/'raw').glob('*') if p.is_file() and p.suffix.lower() in ('.mp4','.mkv','.webm','.mov') and p.resolve().is_relative_to(work/'raw')]
        if len(raw)!=1: yield clip,None,'Original missing or ambiguous; do not redownload automatically'; continue
        t=work/'transcripts'/(raw[0].stem+'.json')
        if not t.is_file() or not t.resolve().is_relative_to(work/'transcripts'): yield clip,None,'Retained transcript missing'; continue
        if not PublishingAuthorization(config).verify(clip)[0]: yield clip,None,'Source authorization no longer valid'; continue
        if not valid_highlight(c,*limits(config,j['source_id'])): yield clip,None,'Old source duration not eligible'; continue
        yield clip,(j,result,c,work,raw[0],t),None


def regenerate(config,queue_id=None,apply=False):
    pub=config['publishing']; proc=config['processing']; queue=PublishingQueue(pub['database_path']); channel=pub.get('channel_id','default'); results=[]
    with ExitStack() as stack:
        for lock in (config['orchestrator']['instance_lock'],pub['worker_lock'],ROOT/'data'/'shared_processing.lock'):
            stack.enter_context(ApplicationLock(lock))
        for clip,match,reason in candidates(config,queue_id):
            row={'old_queue_id':clip['id'],'status':'eligible' if match else 'blocked','reason':reason}; results.append(row)
            if not match or not apply: continue
            try:
                j,result,c,work,raw,t=match; meta=result['source_metadata']; transcript=json.loads(t.read_text(encoding='utf-8'))
                a,b=c['start'],c['end']; words=[w.get('word','').strip() for seg in transcript['segments'] for w in seg.get('words',[]) if w.get('end',0)>a and w.get('start',0)<b]
                h=dict(rank=1,start=a,end=b,duration=b-a,score=c['score'],transcript=' '.join(words))
                cfg=dict(config,_source_context=dict(title=meta['title'],url=meta['video_url'],source_id=j['source_id'],category=j['category']))
                cfg['editing_v12']=dict(config.get('editing_v12',{}),enabled=True)
                # A new path is mandatory. Keep the old queue record and fingerprint.
                newdir=Path(proc['workspace_directory']).resolve()/'regenerated'/f"q{clip['id']}-{uuid.uuid4().hex[:10]}"/'clips'
                r=render(cfg,raw,transcript,h,newdir); verify_media(r['video'],minimum=limits(cfg,j['source_id'])[0],maximum=limits(cfg,j['source_id'])[1]+.1,vertical=True)
                generator=MetadataGenerator(cfg.get('metadata',{})); kind=r['editing_evidence']['decision']['classification']['category']; item=generator.generate(r,h,category='irl' if kind=='sports' else kind,source_credit=clip.get('source_credit')); item.update(source_url=meta['video_url'],title=contextual_title(meta['title'],h['transcript'],kind,clip.get('source_credit')),editing_evidence=r['editing_evidence'])
                if not queue.add_clip(item,channel_id=channel,auto_approve=False): raise ValueError('Exact duplicate already registered')
                index_registered_metadata(queue,[item],channel)
                row.update(status='regenerated_pending_review',path=r['video'],new_queue_id=next(x['id'] for x in queue.get_clips() if x['channel_id']==channel and x['video_path']==r['video']))
                (newdir.parent/'replacement.json').write_text(json.dumps(row,indent=2),encoding='utf-8')
            except Exception as exc: row.update(status='failed',reason=type(exc).__name__+': '+str(exc)[:160])
    return results


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--config',default='config.yaml'); p.add_argument('--queue-id',type=int); p.add_argument('--apply',action='store_true'); a=p.parse_args()
    c=yaml.safe_load(Path(a.config).read_text(encoding='utf-8-sig')); print(json.dumps(regenerate(c,a.queue_id,a.apply),indent=2)); print('Original clips and upload recovery records preserved. Replacements remain pending review and require duplicate review.')

if __name__=='__main__': main()
