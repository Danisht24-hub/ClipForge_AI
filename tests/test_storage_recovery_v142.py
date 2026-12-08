"""Offline: real FFmpeg packet hashes, SQLite, simulated disk pressure and download selection."""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace, ModuleType
from unittest.mock import patch
from pipeline import lifecycle
from pipeline.storage_planning import StorageDeferred, plan_formats, headroom, adaptive_timeout, downstream_bytes
from pipeline.merge_recovery import write_receipt, recover_attempt, recover_job, stream_hash
from pipeline.processing_checkpoint import restore_source
from pipeline.processing_queue import ProcessingQueue
from pipeline.continuous_flow import stage_from_log
from pipeline.intelligent_editing import contextual_title

G=lifecycle.GIB
VID='abcdefghijk'
META=SimpleNamespace(video_id=VID,channel_id='UC'+'a'*22,duration_seconds=3)

def ff(*args):
    subprocess.run(['ffmpeg','-v','error','-xerror','-y',*map(str,args)],check=True,timeout=60,capture_output=True)

def fixture(root,attempt,mode='temp'):
    w=root/'job_1'/('attempt_'+attempt); raw=w/'raw'; raw.mkdir(parents=True)
    video=raw/f'{VID}.f616.mp4'; audio=raw/f'{VID}.f140-1.m4a'; temp=raw/f'{VID}.temp.mp4'
    ff('-f','lavfi','-i','testsrc2=size=160x90:rate=10','-t','3','-c:v','mpeg4',video)
    ff('-f','lavfi','-i','sine=frequency=440:sample_rate=44100','-t','3','-c:a','aac',audio)
    if mode=='temp': ff('-i',video,'-i',audio,'-c','copy',temp)
    elif mode=='broken': temp.write_bytes(b'broken temporary merge')
    write_receipt(w,META,{'ids':['616','140-1']})
    return w,video,audio,temp

def main():
    formats=[dict(format_id='616',ext='mp4',height=1080,vcodec='vp9',acodec='none',filesize=3.268*G),
             dict(format_id='135',ext='mp4',height=480,vcodec='avc1',acodec='none',filesize=.55*G),
             dict(format_id='140-1',ext='m4a',vcodec='none',acodec='aac',filesize=.143*G),
             dict(format_id='18',ext='mp4',height=360,vcodec='avc1',acodec='aac',filesize=.1*G)]
    # Exact production numbers: 24.04 GiB used, 30 GiB cap, 9481s source.
    assert plan_formats(formats,9481,1080,(30-24.04)*G,3)['selector']=='135+140-1'
    assert plan_formats(formats,9481,1080,12*G,3)['selector']=='616+140-1'
    try: plan_formats(formats,9481,1080,.5*G,3); raise AssertionError('oversized transfer accepted')
    except StorageDeferred: pass
    assert plan_formats([dict(formats[1],format_id='mux',acodec='aac'),*formats],9481,1080,2*G,3)['selector']=='mux'
    try: plan_formats([dict(formats[0],filesize=None)],9481,1080,20*G,3);raise AssertionError('unknown size accepted')
    except StorageDeferred: pass
    cfg={'lifecycle':{'protect':True,'min_free_gb':20,'max_media_gb':30},'editing_v12':{'enabled':True,'shared_media_gb':30}}
    with patch('pipeline.lifecycle.storage_stats',return_value={'media_bytes':20*G,'free_bytes':90*G}), patch('pipeline.lifecycle.shared_storage_stats',return_value={'media_bytes':24.04*G,'free_bytes':90*G}):
        assert abs(headroom(cfg)/G-5.96)<1e-6
    print('PASS: production-sized merge rejected before download, lower resolution selected, minimum quality and disk reserve enforced')
    with TemporaryDirectory() as td:
        root=Path(td).resolve(); w,v,a,t=fixture(root,'a')
        hashes=[stream_hash(v,'0:v:0'),stream_hash(a,'0:a:0')]
        assert recover_attempt(w,VID,SimpleNamespace(**dict(META.__dict__,channel_id='UC'+'b'*22)))=='none' and t.exists()
        assert recover_attempt(w,VID,META)=='recovered'
        final=w/'raw'/f'{VID}.mp4'
        assert final.exists() and not v.exists() and not a.exists() and not t.exists()
        assert hashes==[stream_hash(final,'0:v:0'),stream_hash(final,'0:a:0')]
        dst,prior,e=restore_source(w.parent/'attempt_next',META);assert prior==w and dst.exists() and os.path.samefile(dst,final)
        print('PASS: interrupted temp merge packet hashes match, durable checkpoint, redundant streams reclaimed, hardlinked retry')
        # Separate root avoids selecting a previously recovered attempt.
        w,v,a,t=fixture(root/'broken','b','broken')
        with patch('pipeline.storage_planning.headroom',return_value=0):
            assert recover_attempt(w,VID,META,config=cfg)=='waiting'
        assert v.exists() and a.exists() and not (w/'source_checkpoint.json').exists()
        with patch('pipeline.storage_planning.headroom',return_value=G):
            assert recover_attempt(w,VID,META,config=cfg)=='recovered'
        assert not v.exists() and not a.exists()
        print('PASS: complete split streams retained when merge cannot fit, remuxed locally when capacity returns')
        w,v,a,t=fixture(root/'untrusted','c'); (w/'download_receipt.json').unlink()
        assert recover_attempt(w,VID,META,config=cfg)=='none' and t.exists() and v.exists() and a.exists()
        w,v,a,t=fixture(root/'nocleanup','d')
        assert recover_attempt(w,VID,META,cleanup=False,config=cfg)=='recovered' and v.exists() and a.exists()
        assert recover_attempt(w,VID,META,cleanup=True,config=cfg)=='recovered' and not v.exists() and not a.exists()
        print('PASS: unjournaled files never auto-adopted, cleanup opt-out respected, leftover originals recovered idempotently')
        partial=root/'fragment.mp4.part-Frag3';partial.write_bytes(b'123');assert lifecycle.media_usage([root])['media_bytes']>=3 and lifecycle.is_media(partial)
        w=root/'deadline';w.mkdir();(w/'verified_duration.json').write_text(json.dumps(dict(video_id=VID,duration=9481)))
        assert adaptive_timeout({},w,VID)>7200 and adaptive_timeout({'job_timeout_seconds':10},w,VID)==10
        assert adaptive_timeout({},w,'wrong')==7200 and adaptive_timeout({'adaptive_job_timeout':False},w,VID)==7200
        f=root/'worker.log';f.write_text('[STAGE 1] Downloading video\n[Merger] Merging formats\n');assert stage_from_log(f)=='Merging'
        assert contextual_title('Habits That Make People Dislike You ! | FO123','Donald Trump has an extraordinary handshake.','podcast')=='“Donald Trump has an extraordinary handshake”'
        assert contextual_title('Habits That Make People Dislike You ! | FO123','They want for nothing more in their lives.','podcast')=='Habits That Make People Dislike You'
        q=ProcessingQueue(root/'queue.db');jid=q.add_job('fixture',VID,'https://www.youtube.com/watch?v='+VID,reuse_authorized=True,max_attempts=1)
        j=q.claim_next_job('worker',require_metadata_verified=False);assert q.defer_for_storage(jid,'worker',j['claim_token'],'Storage protection: preflight')
        assert q.get_job(jid)['attempts']==0 and q.get_job(jid)['status']=='retry_wait'
        from pipeline.encoding_recovery import retry_fixed_long_audio_failures
        import yaml
        sources=root/'sources.yaml'; sources.write_text(yaml.safe_dump({'version':1,'sources':[{'id':'fixture','name':'Fixture','channel_id':META.channel_id,'enabled':True,'reuse_authorized':True}]}),encoding='utf-8')
        with q._connect() as c:
            c.execute("UPDATE processing_jobs SET status='failed',error_message='Unable to allocate 2.69 GiB for an array with shape (1, 897226, 201) and data type complex128' WHERE id=?",(jid,))
        auth=q.add_job('fixture','12345678901','https://www.youtube.com/watch?v=12345678901',reuse_authorized=True)
        with q._connect() as c: c.execute("UPDATE processing_jobs SET status='failed',error_message='Source authentication required' WHERE id=?",(auth,))
        source_cfg={'source_monitor':{'sources_file':str(sources)}}
        assert retry_fixed_long_audio_failures(source_cfg,q)==[jid] and q.get_job(jid)['status']=='pending'
        assert q.get_job(auth)['status']=='failed' and retry_fixed_long_audio_failures(source_cfg,q)==[]
        print('PASS: fragment accounting, verified-duration deadline, merge progress, extractive titles, durable storage deferral and one-time long-audio retry')
    # Exercise the real ingestion adapter with a fake extractor, not a network call.
    fake=ModuleType('yt_dlp'); real=sys.modules.get('yt_dlp'); sys.modules['yt_dlp']=fake
    try:
        from pipeline.video_ingestion import VideoIngestion
    finally:
        if real is None: sys.modules.pop('yt_dlp',None)
        else: sys.modules['yt_dlp']=real
    calls=[]
    class YDL:
        def __init__(self,options): self.options=options
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def extract_info(self,url,download=False):
            calls.append(download)
            info=dict(id=VID,channel_id=META.channel_id,title='Fixture',duration=9481,formats=formats,is_live=False)
            if download:
                assert self.options['format']=='135+140-1'
                assert self.options['match_filter'](info) is None
                assert self.options['match_filter'](dict(info,channel_id='wrong'))
                dest=Path(self.options['outtmpl']).parent/(VID+'.mp4');dest.write_bytes(b'fixture');info['filepath']=str(dest)
            return info
        def prepare_filename(self,info):return info['filepath']
    fake.YoutubeDL=YDL
    with TemporaryDirectory() as td:
        work=Path(td).resolve(); md=SimpleNamespace(**dict(META.__dict__,duration_seconds=9481))
        ing=VideoIngestion(dict(download_directory=str(work/'raw'),_managed_download=dict(config=cfg,metadata=md,workspace=work,max_clips=3)))
        with patch('pipeline.storage_planning.headroom',return_value=.5*G):
            try: ing.download('fixture');raise AssertionError('download should have deferred')
            except StorageDeferred: pass
        assert calls==[False] and not (work/'download_receipt.json').exists()
        with patch('pipeline.storage_planning.headroom',return_value=5.96*G):
            path,info=ing.download('fixture')
        assert calls==[False,False,True] and path.exists() and json.loads((work/'download_receipt.json').read_text())['ids']==['135','140-1']
    print('PASS: actual ingestion adapter refuses download before transfer, journals selected format, verifies source identity (mocked extractor)')

if __name__=='__main__': main()
