"""Non-destructive single-clip editing and bounded transcript corrections."""
import hashlib
import math
from pathlib import Path
from pipeline.creator_jobs import read_json, scoped, MEDIA, AUDIO

VERSION='0.9.0-alpha'


def number(value):
    x=float(value)
    if not math.isfinite(x): raise ValueError('Use finite timestamps')
    return x


def bounds(start,end,duration):
    start,end,duration=map(number,(start,end,duration))
    if not 0<=start<end<=duration+.001 or not 1<=end-start<=120:
        raise ValueError('Select 1–120 seconds within the source duration')
    return start,min(end,duration)


def source(jobs,jid):
    work=jobs.job(jid); spec=read_json(work/'job.json')
    return scoped(work,'input'+spec['input_suffix'],MEDIA)


def transcript(jobs,jid):
    return read_json(scoped(jobs.job(jid)/'transcripts','input.json',{'.json'}))


def words_in(data,start,end):
    out=[]
    for i,seg in enumerate(data['segments']):
        for k,w in enumerate(seg.get('words',[])):
            if w['end']>start and w['start']<end:
                out.append(dict(segment=i,word=k,text=w['word'],start=w['start'],end=w['end']))
    if len(out)>1200: raise ValueError('Too many caption words in this range')
    return out


def apply_edits(data,edits,start,end):
    if not isinstance(edits,list) or len(edits)>1200: raise ValueError('Invalid caption edits')
    valid={(w['segment'],w['word']) for w in words_in(data,start,end)}
    seen=set(); touched=set()
    for edit in edits:
        if not isinstance(edit,dict): raise ValueError('Invalid caption correction')
        i,k=edit.get('segment'),edit.get('word')
        if type(i) is not int or type(k) is not int or (i,k) not in valid or (i,k) in seen: raise ValueError('Caption edit outside selected source range')
        seen.add((i,k)); touched.add(i)
        w=data['segments'][i]['words'][k]; text=edit.get('text','')
        if not isinstance(text,str) or len(text)>100 or any(ord(c)<32 for c in text): raise ValueError('Invalid caption text')
        a,b=number(edit['start']),number(edit['end'])
        if not 0<=a<b<=data['duration']+.001 or b-a>10 or b<=start or a>=end: raise ValueError('Invalid caption time')
        w.update(word=text,start=a,end=b)
    for i in touched:
        seg=data['segments'][i]; seg['text']=' '.join(w['word'] for w in seg['words']).strip()
    return data


def validated_edit(jobs,parent,raw):
    state=read_json(parent/'state.json'); old=read_json(parent/'job.json')
    if state['status'] not in ('completed','no_clips_generated'): raise ValueError('Select a finished source job')
    if old.get('transcription')!=jobs.config.get('transcription'): raise ValueError('Transcription settings changed; regenerate the source first')
    data=transcript(jobs,parent.name)
    from pipeline.creative_editor import probe_duration
    duration=min(number(data['duration']),probe_duration(source(jobs,parent.name)))
    start,end=bounds(raw['manual_start'],raw['manual_end'],duration)
    edits=raw.get('caption_edits',[])
    apply_edits(data,edits,start,end)  # validate without modifying parent file
    return dict(start=start,end=end,caption_edits=edits)


def manual_highlight(data,manual):
    start,end=bounds(manual['start'],manual['end'],data['duration'])
    apply_edits(data,manual.get('caption_edits',[]),start,end)
    text=' '.join(w['text'] for w in words_in(data,start,end)).strip()
    return dict(rank=1,start=start,end=end,duration=end-start,score=1.0,transcript=text,features={'manual':True})


def fingerprint(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''): digest.update(block)
    return digest.hexdigest()


class Cancelled(RuntimeError):
    pass

def check_cancel(config):
    marker=config.get('_creator_cancel_marker')
    if marker and Path(marker).is_file(): raise Cancelled('Cancelled at processing stage boundary')
