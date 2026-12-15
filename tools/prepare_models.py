"""Explicit opt-in model installation into a per-OS-account local cache."""
import argparse
from pathlib import Path
import shutil
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline.release_guard import model_cache
from pipeline.application_lock import ApplicationLock


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--download',action='store_true');p.add_argument('--model',choices=('tiny','base','small','medium'),default='small');a=p.parse_args()
    cache=model_cache()
    if not cache.exists() and not a.download:
        print('Shared model cache absent. Use --download explicitly.');return 1
    if a.download and shutil.disk_usage(cache.parent if cache.parent.exists() else Path.home()).free<3*1024**3:
        print('At least 3 GiB free space is required before model setup.');return 1
    cache.mkdir(parents=True,exist_ok=True)
    from faster_whisper.utils import download_model
    with ApplicationLock(cache/'model-setup.lock'):
        download_model(a.model,cache_dir=str(cache),local_files_only=not a.download)
    print('Whisper model is available in the shared cache. Inference requires separate testing.')
    return 0

if __name__=='__main__':
    try:raise SystemExit(main())
    except Exception as exc:print('Model setup stopped:',type(exc).__name__,file=sys.stderr);raise SystemExit(1)
