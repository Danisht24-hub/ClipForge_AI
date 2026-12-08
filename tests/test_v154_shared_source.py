"""Offline cross-profile source and transcript reuse with real media and SQLite."""
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import yaml
from pipeline import lifecycle
from pipeline.processing_checkpoint import record_source, record_transcript
from pipeline.shared_source_library import donors, restore_shared_source, restore_shared_transcript

META=SimpleNamespace(video_id='abcdefghijk', channel_id='UC'+'a'*22, duration_seconds=3)
SETTINGS={'model':'small','language':'en','word_timestamps':True}


def write_yaml(path,data):
    path.write_text(yaml.safe_dump(data),encoding='utf-8')


def main():
    with TemporaryDirectory() as td:
        root=Path(td).resolve()
        def profile(name):
            p=root if name=='default' else root/'data'/'profiles'/name
            p.mkdir(parents=True,exist_ok=True)
            source=p/'sources.yaml'; db=p/'jobs.db'; work=p/'work'; work.mkdir()
            src={'version':1,'sources':[dict(id='s',name='Authorized fixture',channel_id=META.channel_id,enabled=True,reuse_authorized=True)]}
            c=dict(processing=dict(workspace_directory=str(work),database_path=str(db)),source_monitor=dict(sources_file=str(source)),ingestion={'preferred_resolution':480},lifecycle={'protect':False})
            write_yaml(p/'config.yaml',c); write_yaml(source,src)
            return p,c,src
        a,ca,sa=profile('default'); b,cb,sb=profile('fixture'); work=a/'work'/'job_1'/'attempt_completed'; raw=work/'raw'; raw.mkdir(parents=True)
        video=raw/(META.video_id+'.mp4')
        subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=size=640x480:rate=10','-f','lavfi','-i','sine=frequency=440:sample_rate=16000','-t','3','-c:v','mpeg4','-c:a','aac',str(video)],check=True,timeout=30,capture_output=True)
        e=record_source(work,video,META); transcript=work/'transcripts'/(META.video_id+'.json'); transcript.parent.mkdir()
        transcript.write_text(json.dumps({'duration':3,'segments':[{'start':0,'end':2,'text':'fixture'}]}),encoding='utf-8');record_transcript(work,transcript,SETTINGS)
        result={'success':True,'metadata_verified':True,'source_metadata':vars(META),'workspace':str(work)}
        with closing(sqlite3.connect(a/'jobs.db')) as db:
            db.execute('CREATE TABLE processing_jobs(id INTEGER PRIMARY KEY, source_id TEXT, platform TEXT, video_id TEXT, status TEXT, metadata_verified INTEGER, reuse_authorized INTEGER,result_json TEXT)')
            db.execute('INSERT INTO processing_jobs VALUES (?,?,?,?,?,?,?,?)',(1,'s','youtube',META.video_id,'completed',1,1,json.dumps(result)));db.commit()
        def attempt(n):
            w=b/'work'/'job_2'/('attempt_'+n); w.mkdir(parents=True); return w
        dest=attempt('target')
        def find():return donors(b/'config.yaml',dest,META,root=root)
        assert find()==[work]
        # Both the source and target must be currently authorized and registered.
        for profile_dir,source in ((a,sa),(b,sb)):
            source['sources'][0]['reuse_authorized']=False;write_yaml(profile_dir/'sources.yaml',source);assert find()==[]
            source['sources'][0]['reuse_authorized']=True;write_yaml(profile_dir/'sources.yaml',source)
        # A malformed donor configuration must never block the receiving job.
        (a/'config.yaml').write_text('processing: [invalid',encoding='utf-8');assert find()==[];write_yaml(a/'config.yaml',ca)
        cb['processing']['shared_source_reuse']=False;write_yaml(b/'config.yaml',cb);assert find()==[];cb['processing']['shared_source_reuse']=True;write_yaml(b/'config.yaml',cb)
        (a/'config.yaml').rename(a/'config.archived.yaml'); assert find()==[]; (a/'config.archived.yaml').rename(a/'config.yaml')
        ca['processing']['shared_source_reuse']=False;write_yaml(a/'config.yaml',ca);assert find()==[];ca['processing']['shared_source_reuse']=True;write_yaml(a/'config.yaml',ca)
        with closing(sqlite3.connect(a/'jobs.db')) as db:
            db.execute("UPDATE processing_jobs SET status='running'");db.commit();assert find()==[]
            db.execute("UPDATE processing_jobs SET status='completed'");db.commit()
        assert donors(b/'config.yaml',dest,SimpleNamespace(**dict(vars(META),channel_id='UC'+'b'*22)),root=root)==[]
        assert find()==[work]
        # A link is not a second physical copy, and the receiving profile can
        # survive the ordinary retention of the original filename.
        copied,prior,ce=restore_shared_source(dest,META,cb,1,find()); assert copied and prior==work and ce['sha256']==e['sha256']
        assert os.path.samefile(video,copied)
        assert lifecycle.media_usage([a/'work',b/'work'])['media_bytes']==video.stat().st_size
        assert not restore_shared_transcript(dest,META,ce,dict(SETTINGS,language='fr'),copied.stem,find())
        assert restore_shared_transcript(dest,META,ce,SETTINGS,copied.stem,find())
        assert json.loads((dest/'transcripts'/(copied.stem+'.json')).read_text(encoding='utf-8'))==json.loads(transcript.read_text(encoding='utf-8'))
        # Destination storage cap and cross-volume failure are cache misses.
        protected=dict(cb,lifecycle={'protect':True,'max_media_gb':1,'min_free_gb':1})
        with patch('pipeline.lifecycle.storage_stats',return_value={'media_bytes':lifecycle.GIB-1,'free_bytes':20*lifecycle.GIB}):
            assert restore_shared_source(attempt('full'),META,protected,1,find())==(None,None,None)
        with patch('pipeline.shared_source_library.os.link',side_effect=OSError('different filesystem')):
            assert restore_shared_source(attempt('crossdisk'),META,cb,1,find())==(None,None,None)
        assert restore_shared_source(attempt('resolution'),META,dict(cb,ingestion={'preferred_resolution':360}),1,find())==(None,None,None)
        # Verify digest failure without modifying an already-linked input.
        other=work/'raw'/'other.mp4';other.write_bytes(video.read_bytes()+b'changed');side=work/'source_checkpoint.json'
        side.write_text(json.dumps(dict(e,relative=str(other.relative_to(work)))),encoding='utf-8')
        assert restore_shared_source(attempt('tampered'),META,cb,1,find())==(None,None,None)
        side.write_text(json.dumps(e),encoding='utf-8');other.unlink()
        try:
            symlink=work/'raw'/'link.mp4';symlink.symlink_to(video)
        except OSError: print('SKIP: symlink creation denied')
        else:
            side.write_text(json.dumps(dict(e,relative=str(symlink.relative_to(work)))),encoding='utf-8')
            assert restore_shared_source(attempt('link'),META,cb,1,find())==(None,None,None)
            side.write_text(json.dumps(e),encoding='utf-8');symlink.unlink()
        # Existing donor cleanup can remove its link; transcript may still be
        # used after a fresh verified download with exactly the same hash.
        video.unlink();assert copied.is_file();assert restore_shared_source(attempt('missing'),META,cb,1,find())==(None,None,None)
        replay=attempt('replay'); (replay/'raw').mkdir(); replayvideo=replay/'raw'/copied.name;os.link(copied,replayvideo);re=record_source(replay,replayvideo,META)
        assert restore_shared_transcript(replay,META,re,SETTINGS,replayvideo.stem,find())
        print('PASS: authorized local cross-profile recording hardlinks, matching transcript reuse, storage deduplication, donor cleanup, authorization, archive, hash, resolution and disk guards')

if __name__=='__main__':main()
