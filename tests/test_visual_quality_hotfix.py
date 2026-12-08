"""Regression for low-key podcast footage; optional local real clip arguments."""
import sys
from pathlib import Path
import tempfile
import subprocess
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pipeline.intelligent_editing import _frame_usable, sample_quality, ffmpeg_sample_quality, audio_quality
from pipeline.preview_media import probe


def main():
    # A logo and a caption alone cannot make an otherwise black frame usable.
    black=np.zeros((170,96),dtype=np.uint8)
    captions=black.copy(); captions[121:124,10:80]=220; captions[60:64,90:94]=255
    assert not _frame_usable(black,True)
    assert not _frame_usable(captions,True)
    assert not _frame_usable(captions,False)
    assert not _frame_usable(np.full_like(black,128),True)
    print('PASS: black, flat, caption/logo-only images remain rejected')
    with tempfile.TemporaryDirectory() as td:
        path=Path(td)/'black.mp4'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=black:s=180x320:r=5','-f','lavfi','-i','sine=frequency=440','-t','4','-c:v','libx264','-threads','1','-c:a','aac',str(path)],check=True,timeout=30)
        result=ffmpeg_sample_quality(path,0,4,layout='blurred_background')
        assert result['readable']==8 and result['usable']==0 and not result['pass'],result
        print('PASS: real black vertical video with audible audio remains rejected')
        assert not ffmpeg_sample_quality(Path(td)/'missing.mp4',0,4)['pass']
        print('PASS: missing file remains rejected')
    for item in sys.argv[1:]:
        path=Path(item); dur=float(probe(path)['format']['duration'])
        primary=sample_quality(path,0,dur,layout='blurred_background')
        fallback=ffmpeg_sample_quality(path,0,dur,layout='blurred_background')
        audio=audio_quality(path)
        print(path.name,primary,fallback,audio)
        assert primary['pass'] and primary['vertical'] and fallback['pass'] and audio['pass']
    print('ALL VISUAL QUALITY HOTFIX CHECKS PASSED')

if __name__=='__main__': main()
