"""Profile-scoped H.264 preview proxies for incompatible source codecs.
Original source files are never changed. All callers must resolve a scoped source first.
"""
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

_GATE=threading.Lock()
_MAX_UPLOAD=512*1024*1024
_MAX_CACHE=4*1024**3


def probe(path):
    try:
        out=subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(path)],timeout=30,stderr=subprocess.PIPE)
        return json.loads(out)
    except (OSError,subprocess.SubprocessError,ValueError) as exc:
        raise ValueError('Unable to inspect video; check FFprobe and source media') from exc


def compatible(path,info):
    videos=[s for s in info.get('streams',[]) if s.get('codec_type')=='video']
    audio=[s for s in info.get('streams',[]) if s.get('codec_type')=='audio']
    return (path.suffix.lower()=='.mp4' and bool(videos) and videos[0].get('codec_name')=='h264'
            and videos[0].get('pix_fmt') in ('yuv420p','yuvj420p')
            and (not audio or audio[0].get('codec_name')=='aac'))


def cache_dir(jobs):
    base=(jobs.assets/'preview_cache').resolve()
    if not base.is_relative_to(jobs.assets.resolve()): raise ValueError('Invalid preview cache location')
    base.mkdir(parents=True,exist_ok=True)
    return base


def proxy(jobs,path,force=False):
    path=Path(path).resolve(); info=probe(path)
    if compatible(path,info) and not force: return path
    if not any(s.get('codec_type')=='video' for s in info.get('streams',[])): raise ValueError('Input has no video stream')
    duration=float(info.get('format',{}).get('duration',0))
    if not 0<duration<=14400: raise ValueError('Preview supports up to four hours of video')
    base=cache_dir(jobs); stat=path.stat()
    key=hashlib.sha256(f'preview-v1:{path}:{stat.st_size}:{stat.st_mtime_ns}'.encode()).hexdigest()
    out=base/(key+'.mp4')
    if out.is_file() and out.stat().st_size: return out
    with _GATE:
        if out.is_file() and out.stat().st_size: return out
        # Retain recent previews and protect the local disk. No original media is removed.
        for old in sorted(base.glob('*.mp4'),key=lambda p:p.stat().st_mtime):
            if time.time()-old.stat().st_mtime>7*86400: old.unlink(missing_ok=True)
        if sum(p.stat().st_size for p in base.glob('*.mp4'))>=_MAX_CACHE or shutil.disk_usage(base).free<1024**3:
            raise ValueError('Preview cache/disk limit reached; clear old preview cache files')
        tmp=base/(key+'.'+uuid.uuid4().hex+'.tmp.mp4')
        try:
            cmd=['ffmpeg','-nostdin','-hide_banner','-loglevel','error','-y','-threads','2','-i',str(path),'-map','0:v:0','-map','0:a:0?',
                 '-vf',"scale=w='min(960,iw)':h=-2:force_original_aspect_ratio=decrease,setsar=1",'-c:v','libx264','-threads','2','-preset','ultrafast','-crf','27','-pix_fmt','yuv420p','-c:a','aac','-b:a','96k','-movflags','+faststart',str(tmp)]
            subprocess.run(cmd,check=True,timeout=1800,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            if not tmp.is_file() or not tmp.stat().st_size: raise ValueError('Preview conversion produced no media')
            if tmp.stat().st_size+sum(p.stat().st_size for p in base.glob('*.mp4') if p!=tmp)>_MAX_CACHE: raise ValueError('Preview exceeds cache limit')
            os.replace(tmp,out)
        except (subprocess.SubprocessError,OSError) as exc:
            raise ValueError('Could not prepare compatible video preview; check FFmpeg and source file') from exc
        finally: tmp.unlink(missing_ok=True)
    return out


def uploaded_proxy(jobs,handler):
    """Read a bounded, explicitly authorized browser upload, then remove the temporary original."""
    import hmac
    if not hmac.compare_digest(handler.headers.get('X-ClipForge-Token',''),handler.app_token): raise ValueError('Invalid confirmation token')
    if handler.headers.get('X-ClipForge-Rights')!='yes': raise ValueError('Confirm rights before previewing an upload')
    size=int(handler.headers.get('Content-Length','0'))
    if not 0<size<=_MAX_UPLOAD: raise ValueError('Preview upload must be at most 512 MB')
    ext=handler.headers.get('X-ClipForge-Extension','').lower()
    if ext not in ('.mp4','.mkv','.mov','.webm'): raise ValueError('Unsupported video extension')
    base=cache_dir(jobs); tmp=base/('upload_'+uuid.uuid4().hex+ext)
    try:
        with tmp.open('xb') as f:
            remaining=size
            while remaining:
                data=handler.rfile.read(min(1024*1024,remaining))
                if not data: raise ValueError('Incomplete preview upload')
                f.write(data); remaining-=len(data)
        out=proxy(jobs,tmp,force=True)
        return out.name
    finally: tmp.unlink(missing_ok=True)
