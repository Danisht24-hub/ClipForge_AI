"""Offline tests for the Creator Studio usability/performance upgrade."""
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
from pipeline.creator_progress import progress
from pipeline.visual_analysis import VisualAnalyzer
from pipeline.creator_brand import build_outro
from pipeline.creative_editor import probe_duration
import json

def main():
    with TemporaryDirectory() as temp:
        root=Path(temp)
        assert progress(root,'pending')[0]=='Queued'
        (root/'worker.log').write_text('STAGE 3 — HIGHLIGHT DETECTION\n[INFO] Analysed 50 frames\nsecret-value',encoding='utf-8')
        assert progress(root,'running')==('Highlight detection','50 sampled frames')
        (root/'worker.log').write_text('STAGE 4 — EDITING\nRendering highlight #2\nframe=4 time=00:00:01.25',encoding='utf-8')
        assert progress(root,'running')==('Rendering','Clip 2 · encoded 00:00:01.25')
        assert progress(root,'completed')[0]=='Completed'
        video=root/'fixture.mp4'
        subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=size=320x180:rate=10','-t','4','-c:v','libx264',str(video)],check=True)
        result=VisualAnalyzer({'sample_interval':.5}).analyse(video)
        assert result['sampled_frames']==8, result['sampled_frames']
        assert [x['timestamp'] for x in result['samples']]==[i*.5 for i in range(8)]
        assert all(0<=x['normalized_motion']<=1 for x in result['samples'])
        from pipeline.creator_settings import normalize
        from pipeline.creator_tracking import corner_facecam
        from creator_music import synthesize
        import wave
        assert normalize({'category':'gaming','auto_facecam':'yes'})['auto_facecam']
        assert corner_facecam(video,0,4,root/'missing.onnx') is None
        track=root/'test.wav'; synthesize(track,120,[(60,64,67)])
        with wave.open(str(track)) as audio: assert audio.getnframes()==16*24000
        brand=root/'brand.json'; brand.write_text(json.dumps({'name':'Fixture','duration':2.5}))
        outro=build_outro(brand,root,{'width':180,'height':320,'fps':10})
        assert abs(probe_duration(outro)-2.5)<.2
    print('PASS: sanitized stage progress, sequential visual sampling, animated outro rendering')
if __name__=='__main__': main()
