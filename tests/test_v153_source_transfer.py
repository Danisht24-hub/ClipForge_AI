"""Offline source migration and stale archive recovery: temporary real profiles and DBs."""
import copy
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
import yaml
from pipeline import source_transfer as st
from pipeline import channel_lifecycle as cl
from pipeline.channel_profiles import create_profile
from pipeline.master_dashboard import Master
from pipeline.application_lock import ApplicationLock
from test_v152_channel_lifecycle import refused, port_range

ROOT=Path(__file__).resolve().parents[1]

def source(sid,letter):
    return dict(id=sid,name='Source '+sid,channel_id='UC'+letter*22,category='irl',detector='v3',enabled=True,reuse_authorized=True,max_clips=3)

def write_sources(root,c,entries):
    p=st.source_file(root,c); st.write_yaml(p,dict(version=1,sources=entries)); return p

def main():
    old=Path.cwd()
    with tempfile.TemporaryDirectory() as td:
        root=Path(td);os.chdir(root)
        try:
            base=yaml.safe_load((ROOT/'config.example.yaml').read_text());c=copy.deepcopy(base)
            c['youtube']['expected_channel_id']='UC'+'a'*22;c['orchestrator']['enabled']=False
            (root/'config.yaml').write_text(yaml.safe_dump(c));(root/'config.example.yaml').write_text(yaml.safe_dump(base));(root/'sources.yaml').write_text('version: 1\nsources: []\n')
            p=create_profile(root,'fixture','UC'+'b'*22,base);d=cl.read_config(p)
            a=write_sources(root,c,[source('one','c'),source('two','d')]);b=st.source_file(root,d)
            with patch('pipeline.master_dashboard.start_verification',return_value='offline fixture'):
                m=Master(root,port_range())
                try:
                    cfg_bytes=(root/'config.yaml').read_bytes(),p.read_bytes()
                    def act(sid='one',mode='copy',**kw):
                        raw=dict(action='source_transfer',profile='default',destination='fixture',source_id=sid,mode=mode,confirm='yes',snapshot=st.digest(a.read_bytes()));raw.update(kw);return m.action(raw)
                    assert 'Source management' in m.page() and 'Transfer from default' in m.page()
                    refused(lambda:act(confirm='no'),'confirm');refused(lambda:act(destination='default'),'different')
                    refused(lambda:act(snapshot='outdated'),'changed')
                    with ApplicationLock(d['publishing']['worker_lock']): refused(act,'running')
                    # Transfer uses the same guarded abandoned-job recovery as archive.
                    from pipeline.processing_queue import ProcessingQueue
                    now=datetime.now(timezone.utc).isoformat()
                    stale=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
                    for config in (c,d):
                        queue=ProcessingQueue(config['processing']['database_path'])
                        with closing(sqlite3.connect(queue.database_path)) as db,db:
                            db.execute("INSERT INTO processing_jobs(source_id,platform,video_id,video_url,category,detector,max_clips,status,created_at,updated_at,heartbeat_at) VALUES ('unrelated','youtube','abandoned','https://example.invalid','general','v3',1,'running',?,?,?)",(now,now,now))
                    before=(a.read_bytes(),b.read_bytes())
                    refused(act,'stale heartbeat window')
                    assert before==(a.read_bytes(),b.read_bytes())
                    for config in (c,d):
                        with closing(sqlite3.connect(config['processing']['database_path'])) as db,db:
                            assert db.execute('SELECT status FROM processing_jobs').fetchone()[0]=='running'
                            db.execute('UPDATE processing_jobs SET heartbeat_at=?',(stale,))
                    with ApplicationLock(d['publishing']['worker_lock']): refused(act,'running')
                    assert cl.rows(cl.local_path(root,d['processing']['database_path']),'processing_jobs',['status'])==[('running',)]
                    result=act()
                    assert '1 added' in result and 'Recovered 2 abandoned' in result
                    for config in (c,d):
                        with closing(sqlite3.connect(config['processing']['database_path'])) as db,db:
                            assert db.execute('SELECT status FROM processing_jobs').fetchone()[0]=='retry_wait'
                            db.execute("DELETE FROM processing_jobs WHERE source_id='unrelated'")
                    item=st.load(root,d)[1]['sources'][0]
                    assert item['id']=='one' and not item['enabled'] and not item['reuse_authorized']
                    assert st.load(root,c)[1]['sources'][0]['enabled']
                    assert '1 already present' in act()
                    # A move of a previously staged identical copy is safe and idempotent.
                    # Interrupt origin update after staging a disabled destination copy.
                    original_write=st.write_yaml
                    def fail_origin(path,value):
                        if path==a: raise PermissionError('fixture file busy')
                        return original_write(path,value)
                    with patch.object(st,'write_yaml',fail_origin):
                        refused(lambda:act(mode='move'),'safely disabled')
                    assert st.load(root,c)[1]['sources'][0]['enabled']
                    assert not st.load(root,d)[1]['sources'][0]['enabled']
                    assert '1 disabled' in act(mode='move')
                    assert not st.load(root,c)[1]['sources'][0]['enabled']
                    # Block moving a source that has outstanding jobs, leave both files untouched.
                    from pipeline.processing_queue import ProcessingQueue
                    q=ProcessingQueue(c['processing']['database_path']);q.add_job('two','pending-video','https://example.invalid',reuse_authorized=True,metadata_verified=True)
                    before=(a.read_bytes(),b.read_bytes())
                    refused(lambda:act('two','move'),'unfinished'); assert before==(a.read_bytes(),b.read_bytes())
                    # Copying a source does not move jobs or history; historical ID collisions refuse.
                    target=ProcessingQueue(d['processing']['database_path']);target.add_job('two','historical-video','https://example.invalid',reuse_authorized=True,metadata_verified=True)
                    refused(lambda:act('two'),'historical'); assert before==(a.read_bytes(),b.read_bytes())
                    with closing(sqlite3.connect(d['processing']['database_path'])) as db,db: db.execute('DELETE FROM processing_jobs')
                    assert '1 added' in act('*')
                    assert len(st.load(root,d)[1]['sources'])==2
                    assert cfg_bytes==((root/'config.yaml').read_bytes(),p.read_bytes())
                    # Fresh heartbeat is not treated as abandoned. An old valid lease is recovered on archive.
                    now=datetime.now(timezone.utc).isoformat(); stale=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
                    proc=d['processing']['database_path']
                    with closing(sqlite3.connect(proc)) as db,db:
                        db.execute("INSERT INTO processing_jobs(source_id,platform,video_id,video_url,category,detector,max_clips,status,created_at,updated_at,heartbeat_at) VALUES ('one','youtube','stale','https://example.invalid','general','v3',1,'running',?,?,?)",(now,now,now))
                    archive=lambda:m.action(dict(action='archive',profile='fixture',confirm='yes'))
                    refused(archive,'recorded as running')
                    with closing(sqlite3.connect(proc)) as db,db: db.execute('UPDATE processing_jobs SET heartbeat_at=?',(stale,))
                    assert 'Recovered 1 abandoned' in archive()
                    assert cl.configurations(root)['fixture'].name=='config.archived.yaml'
                    assert cl.rows(Path(proc),'processing_jobs',['status'])==[('retry_wait',)]
                    print('PASS: source copy / move / all, authorization defaults, duplicate and history protection, locks, stale archive recovery')
                finally: m.close()
        finally: os.chdir(old)

if __name__=='__main__':main()
