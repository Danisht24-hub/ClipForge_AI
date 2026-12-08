"""Offline tests for naturally dark footage and black/caption-only rejection."""
import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import numpy as np
from pipeline.intelligent_editing import sample_quality, ffmpeg_sample_quality, audio_quality
from pipeline.preview_media import probe


def fixture(path, frame):
    h,w=frame.shape
    subprocess.run(['ffmpeg','-v','error','-y','-f','rawvideo','-pixel_format','gray',
                    '-video_size',f'{w}x{h}','-framerate','10','-i','-',
                    '-c:v','libx264','-threads','2','-pix_fmt','yuv420p',str(path)],
                   input=frame.tobytes()*40,check=True,timeout=30)


def main():
    p=argparse.ArgumentParser();p.add_argument('clips',nargs='*',type=Path);a=p.parse_args()
    rng=np.random.default_rng(12)
    black=np.zeros((320,180),np.uint8)
    dim=black.copy();dim[121:198,55:115]=rng.integers(24,90,size=(77,60),dtype=np.uint8)
    # Tiny caption on black must not be mistaken for a visible subject.
    caption=black.copy();caption[151:155,44:136:3]=240
    flat=np.full_like(black,6);white=np.full_like(black,255)
    with tempfile.TemporaryDirectory() as td:
        root=Path(td)
        for name,frame,expected in [('low_light',dim,True),('black',black,False),('caption_only',caption,False),('flat',flat,False),('white',white,False)]:
            f=root/(name+'.mp4');fixture(f,frame)
            for sampler in (sample_quality,ffmpeg_sample_quality):
                result=sampler(f,0,4,layout='blurred_background')
                assert result['pass']==expected,(name,result)
                assert result['readable']==8,result
            print('PASS:',name)
        corrupt=root/'corrupt.mp4';corrupt.write_bytes(b'not a video')
        assert not ffmpeg_sample_quality(corrupt,0,4,layout='blurred_background')['pass']
        print('PASS: corrupt file rejected')
    for clip in a.clips:
        duration=float(probe(clip)['format']['duration'])
        for sampler in (sample_quality,ffmpeg_sample_quality):
            result=sampler(clip,0,duration,layout='blurred_background')
            print(clip.name,result)
            assert result['pass'] and result['vertical'],result
        assert audio_quality(clip)['pass']
    print('ALL LOW-LIGHT QUALITY CHECKS PASSED')

if __name__=='__main__':main()
