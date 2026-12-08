"""Recover only exact, journaled automatic-download attempts. No remote actions."""
import json
import math
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace
from pipeline.lifecycle import scoped_file, is_junction
from pipeline.processing_checkpoint import atomic, record_source

RECEIPT = 'download_receipt.json'


def write_receipt(workspace, metadata, plan):
    atomic(Path(workspace)/RECEIPT, dict(version=1, video_id=metadata.video_id,
        channel_id=metadata.channel_id, duration=metadata.duration_seconds, ids=plan['ids']))


def _run(args):
    return subprocess.run(args, capture_output=True, text=True, encoding='utf-8', errors='replace', check=True, timeout=600).stdout


def probe(path):
    result=json.loads(_run(['ffprobe','-v','error','-show_entries','format=duration:stream=codec_type,duration','-of','json',str(path)]))
    return result


def stream_hash(path, stream):
    output=_run(['ffmpeg','-v','error','-xerror','-i',str(path),'-map',stream,'-c','copy','-f','streamhash','-hash','sha256','-'])
    rows=[line for line in output.splitlines() if line.strip() and not line.startswith('#')]
    if len(rows)!=1: raise ValueError('Invalid stream checksum')
    parts=rows[0].split(',')
    return parts[-1].strip()


def validate_media(path, duration):
    p=probe(path)
    observed=float(p['format']['duration'])
    if not math.isfinite(observed) or abs(observed-duration)>max(3, min(10, duration*.001)):
        raise ValueError('Source duration mismatch')
    kinds=[s['codec_type'] for s in p['streams']]
    if 'audio' not in kinds or 'video' not in kinds: raise ValueError('Missing media stream')
    # Full packet-read check, without decoding.
    _run(['ffmpeg','-v','error','-xerror','-i',str(path),'-map','0:v:0','-map','0:a:0','-c','copy','-f','null','-'])


def _duration_ok(path, duration):
    observed=float(probe(path)['format']['duration'])
    return math.isfinite(observed) and abs(observed-duration)<=max(3,min(10,duration*.001))


def recover_attempt(workspace, video_id, metadata=None, cleanup=True, config=None):
    """Return 'recovered', 'waiting', or 'none'. A temp merge needs both
    original streams and matching packet hashes. A complete split download
    can be remuxed without network access if the projected peak fits.
    """
    w=Path(workspace).absolute()
    if (w.resolve()!=w or not re.fullmatch(r'attempt_[A-Za-z0-9_-]+',w.name)
        or not re.fullmatch(r'job_\d+',w.parent.name) or is_junction(w) or is_junction(w.parent)):
        return 'none'
    receipt=w/RECEIPT
    if not scoped_file(receipt,w): return 'none'
    trusted_split=False
    try:
        e=json.loads(receipt.read_text(encoding='utf-8'))
        if e['version']!=1 or e['video_id']!=video_id or not re.fullmatch(r'[A-Za-z0-9_-]{11}',video_id): return 'none'
        if not re.fullmatch(r'UC[A-Za-z0-9_-]{22}',e['channel_id']): return 'none'
        duration=float(e['duration']); ids=e['ids']
        if not math.isfinite(duration) or duration<=0 or not isinstance(ids,list) or len(ids) not in (1,2) or not all(re.fullmatch(r'[A-Za-z0-9_-]+',i) for i in ids): return 'none'
        if metadata and (metadata.video_id!=video_id or metadata.channel_id!=e['channel_id'] or abs(metadata.duration_seconds-duration)>2): return 'none'
        raw=w/'raw'; final=raw/(video_id+'.mp4'); temp=raw/(video_id+'.temp.mp4')
        originals=[]
        if len(ids)==2:
            originals=[raw/f'{video_id}.f{ids[0]}.mp4',raw/f'{video_id}.f{ids[1]}.m4a']
        both=bool(originals) and all(scoped_file(p,w) for p in originals)
        trusted_split=both
        checkpoint=w/'source_checkpoint.json'
        if checkpoint.exists():
            # Normal successful attempts already have a checkpoint. If there
            # are leftover originals, only reclaim after re-verifying them.
            if not both or not cleanup or not scoped_file(checkpoint,w) or not scoped_file(final,w): return 'none'
            from pipeline.intelligent_editing import digest
            c=json.loads(checkpoint.read_text(encoding='utf-8'))
            if c['video_id']!=video_id or c['channel_id']!=e['channel_id'] or abs(c['duration']-duration)>2 or (w/c['relative']).resolve()!=final or digest(final)!=c['sha256']: return 'none'
        if (final.exists() and not scoped_file(final,w)) or (temp.exists() and not scoped_file(temp,w)):
            return 'none'
        candidate=final if scoped_file(final,w) else temp
        original_hashes=None
        if both:
            if not all(_duration_ok(p,duration) for p in originals): return 'none'
            original_hashes=[stream_hash(p,stream) for p,stream in zip(originals,('0:v:0','0:a:0'))]
        def matches(path):
            if not scoped_file(path,w): return False
            try:
                validate_media(path,duration)
                if original_hashes is None: return path==final
                return original_hashes==[stream_hash(path,stream) for stream in ('0:v:0','0:a:0')]
            except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError): return False
        if not matches(candidate):
            if not both: return 'none'
            # Never overwrite a committed or checkpointed file. A mismatch
            # there needs explicit review, not a destructive automated repair.
            if final.exists() or checkpoint.exists(): return 'waiting'
            if temp.exists():
                if not cleanup: return 'waiting'
                # Original streams were fully packet-read above; only discard
                # the incomplete derived merge, never either original stream.
                temp.unlink()
            if config is None: return 'waiting'
            from pipeline.storage_planning import headroom
            need=int(1.10*sum(p.stat().st_size for p in originals))+1024**2
            if headroom(config)<need: return 'waiting'
            print('[CHECKPOINT] Remuxing complete journaled split streams',flush=True)
            try:
                _run(['ffmpeg','-v','error','-xerror','-n','-i',str(originals[0]),'-i',str(originals[1]),'-map','0:v:0','-map','1:a:0','-c','copy',str(temp)])
            except (OSError,subprocess.SubprocessError): return 'waiting'
            candidate=temp
            if not matches(candidate): return 'waiting'
        if candidate==temp:
            if final.exists(): return 'waiting'
            temp.rename(final)
        record_source(w,final,SimpleNamespace(video_id=video_id,channel_id=e['channel_id'],duration_seconds=duration))
        if both and cleanup:
            for p in originals:
                if scoped_file(p,w):
                    try: p.unlink()
                    except OSError: pass
        print('[CHECKPOINT] Recovered journaled completed download',flush=True)
        return 'recovered'
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):
        # A transient read/write failure is not permission to erase a journaled split download.
        return 'waiting' if trusted_split else 'none'


def recover_job(job_dir, video_id, metadata=None, cleanup=True, config=None):
    root=Path(job_dir).absolute()
    if root.resolve()!=root or not root.is_dir() or is_junction(root): return 'none'
    waiting=False
    for w in root.glob('attempt_*'):
        status=recover_attempt(w,video_id,metadata,cleanup,config)
        if status=='recovered': return status
        waiting |= status=='waiting'
    return 'waiting' if waiting else 'none'
