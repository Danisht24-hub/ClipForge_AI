"""Completed stage checkpoints across isolated attempts, not partial file recovery."""
import json
import os
import uuid
from pathlib import Path
from pipeline.intelligent_editing import digest


def atomic(path,data):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        tmp.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8'); tmp.replace(path)
    finally: tmp.unlink(missing_ok=True)


def record_source(workspace,video,metadata):
    workspace=Path(workspace).resolve(); video=Path(video).resolve()
    if not video.is_relative_to(workspace/'raw'): raise ValueError('Unscoped checkpoint input')
    data={'version':1,'video_id':metadata.video_id,'channel_id':metadata.channel_id,'duration':metadata.duration_seconds,
          'relative':str(video.relative_to(workspace)),'sha256':digest(video)}
    atomic(workspace/'source_checkpoint.json',data)
    return data


def restore_source(workspace,metadata):
    workspace=Path(workspace).resolve()
    for prior in sorted(workspace.parent.glob('attempt_*'),key=lambda p:p.stat().st_mtime,reverse=True):
        if prior==workspace or prior.is_symlink(): continue
        try:
            e=json.loads((prior/'source_checkpoint.json').read_text(encoding='utf-8'))
            if e['version']!=1 or e['video_id']!=metadata.video_id or e['channel_id']!=metadata.channel_id or abs(e['duration']-metadata.duration_seconds)>2: continue
            src=(prior/e['relative']).resolve()
            if not src.is_relative_to(prior/'raw') or src.suffix.lower() not in ('.mp4','.mkv','.webm','.mov') or digest(src)!=e['sha256']: continue
            dst=workspace/'raw'/src.name;dst.parent.mkdir(parents=True,exist_ok=True)
            if dst.exists(): continue
            os.link(src,dst) # same-volume hardlink; if unsupported, safe normal download
            try: atomic(workspace/'source_checkpoint.json',dict(e,relative=str(dst.relative_to(workspace))))
            except OSError:
                dst.unlink(missing_ok=True)
                raise
            print('[CHECKPOINT] Reused verified completed source download',flush=True)
            return dst,prior,e
        except (OSError,ValueError,KeyError,TypeError): continue
    return None,None,None


def record_transcript(workspace,transcript_path,settings):
    workspace=Path(workspace).resolve(); path=Path(transcript_path).resolve()
    if not path.is_relative_to(workspace/'transcripts'): return
    source=json.loads((workspace/'source_checkpoint.json').read_text(encoding='utf-8'))
    atomic(workspace/'transcript_checkpoint.json',{'version':1,'source_hash':source['sha256'],'settings':settings,
           'relative':str(path.relative_to(workspace)),'sha256':digest(path)})


def restore_transcript(workspace,source,settings,video_name):
    workspace=Path(workspace).resolve()
    for prior in sorted(workspace.parent.glob('attempt_*')):
        if prior==workspace or prior.is_symlink(): continue
        try:
            e=json.loads((prior/'transcript_checkpoint.json').read_text(encoding='utf-8'))
            if e['version']!=1 or e['source_hash']!=source['sha256'] or e['settings']!=settings: continue
            src=(prior/e['relative']).resolve()
            if not src.is_relative_to(prior/'transcripts') or src.suffix!='.json' or digest(src)!=e['sha256']: continue
            transcript=json.loads(src.read_text(encoding='utf-8'))
            if not isinstance(transcript.get('segments'),list) or abs(float(transcript['duration'])-source['duration'])>5: continue
            dst=workspace/'transcripts'/(video_name+'.json'); dst.parent.mkdir(parents=True,exist_ok=True)
            atomic(dst,transcript); record_transcript(workspace,dst,settings)
            print('[CHECKPOINT] Reused completed matching transcript',flush=True)
            return True
        except (OSError,ValueError,TypeError,KeyError): continue
    return False
