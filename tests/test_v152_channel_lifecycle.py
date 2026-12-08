"""Offline lifecycle tests: temporary real configs, SQLite, Master and loopback HTTP."""
import copy
import json
import os
import socket
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen
import yaml
from pipeline.master_dashboard import Master, profile_configs
from pipeline.channel_profiles import create_profile
from pipeline.channel_lifecycle import configurations, owned_trees, read_config
from pipeline.application_lock import ApplicationLock
from pipeline.lifecycle import shared_storage_stats

ROOT=Path(__file__).resolve().parents[1]

def refused(fn,contains=None):
    try: fn()
    except (ValueError,RuntimeError,OSError,sqlite3.Error) as e:
        if contains: assert contains.lower() in str(e).lower(), str(e)
    else: raise AssertionError('Expected refusal')

def port_range():
    for port in range(19100,19400,10):
        sockets=[]
        try:
            for n in range(port+1,port+8):
                s=socket.socket();sockets.append(s);s.bind(('127.0.0.1',n))
            return port
        except OSError: pass
        finally:
            for s in sockets:s.close()
    raise RuntimeError('No test ports')

def main():
    old=Path.cwd()
    with tempfile.TemporaryDirectory() as td:
        root=Path(td);os.chdir(root)
        try:
            base=yaml.safe_load((ROOT/'config.example.yaml').read_text())
            c=copy.deepcopy(base);c['youtube']['expected_channel_id']='UC'+'a'*22;c['orchestrator']['enabled']=False
            (root/'config.yaml').write_text(yaml.safe_dump(c));(root/'config.example.yaml').write_text(yaml.safe_dump(base));(root/'sources.yaml').write_text('version: 1\nsources: []\n')
            p=create_profile(root,'fixture','UC'+'b'*22,base);cfg=read_config(p)
            media=p.parent/'processing'/'fixture.mp4';media.parent.mkdir(parents=True);media.write_bytes(b'video fixture')
            token=Path(cfg['youtube']['token_path']);token.parent.mkdir(parents=True);token.write_text('{}')
            # No real network activity even with a fake token.
            with patch('pipeline.master_dashboard.start_verification',return_value='offline fixture'):
                m=Master(root,port_range())
                try:
                    assert 'Channel lifecycle' in m.page()
                    original_port=m.servers['fixture'].server_port
                    other_port=m.servers['default'].server_port
                    other_bytes=(root/'config.yaml').read_bytes()
                    def action(a,n='fixture',**kw): return m.action(dict(action=a,profile=n,**kw))
                    refused(lambda:action('archive'),'confirm')
                    with ApplicationLock(cfg['orchestrator']['instance_lock']): refused(lambda:action('archive',confirm='yes'),'worker is active')
                    with closing(sqlite3.connect(cfg['processing']['database_path'])) as db, db:
                        db.execute("INSERT INTO processing_jobs(source_id,platform,video_id,video_url,category,detector,max_clips,status,created_at,updated_at) VALUES ('s','youtube','fixturevideo','https://example.invalid','general','v3',1,'running','fixture','fixture')")
                    refused(lambda:action('archive',confirm='yes'),'recorded as running')
                    with closing(sqlite3.connect(cfg['processing']['database_path'])) as db, db: db.execute('DELETE FROM processing_jobs')
                    refused(lambda:db.execute('SELECT 1'),'closed database')
                    action('archive',confirm='yes')
                    assert 'fixture' not in m.apps and 'fixture' not in profile_configs(root)
                    ap=configurations(root)['fixture'];assert ap.name=='config.archived.yaml' and media.exists() and token.exists()
                    assert 'Archived' in m.page() and 'Delete local profile' in m.page()
                    refused(lambda:create_profile(root,'duplicate','UC'+'b'*22,base),'already configured')
                    assert (root/'config.yaml').read_bytes()==other_bytes
                    # Shared budget continues counting archived media.
                    with patch('pipeline.lifecycle.__file__',str(root/'pipeline'/'lifecycle.py')):
                        assert shared_storage_stats(c)['media_bytes']>=media.stat().st_size
                    with urlopen(f'http://127.0.0.1:{other_port}/api/status',timeout=5) as response: assert json.load(response)['channel']=='default'
                    m.close();m=Master(root,port_range())
                    assert 'fixture' not in m.apps and 'Archived' in m.page()
                    action('restore',confirm='yes'); assert m.apps['fixture'].config['editing_v12']['pause_uploads']
                    assert m.servers['fixture'].server_port!=m.servers['default'].server_port
                    action('archive',confirm='yes')
                    refused(lambda:action('delete',confirm='yes',delete_name='wrong'),'exact profile name')
                    pub=Path(cfg['publishing']['database_path'])
                    with closing(sqlite3.connect(pub)) as db, db:
                        db.execute('CREATE TABLE IF NOT EXISTS upload_recovery(queue_id INTEGER PRIMARY KEY,state TEXT,visibility_hold INTEGER,publish_at TEXT,schedule_confirmed INTEGER,stored_path TEXT)')
                        db.execute("INSERT INTO upload_recovery(queue_id,state,visibility_hold,publish_at,schedule_confirmed) VALUES (999,'reconciliation_required',0,NULL,0)")
                    refused(lambda:action('delete',confirm='yes',delete_name='fixture'),'unresolved')
                    assert media.exists()
                    with closing(sqlite3.connect(pub)) as db, db: db.execute('DELETE FROM upload_recovery WHERE queue_id=999')
                    # Connection.__exit__ commits/rolls back but does not close. Verify
                    # the fixture really releases its SQLite handle before permanent deletion.
                    refused(lambda:db.execute('SELECT 1'),'closed database')
                    # A linked folder is refused, not followed.
                    foreign=root/'foreign';foreign.mkdir();(foreign/'keep.mp4').write_bytes(b'keep')
                    link=media.parent/'link'
                    try: link.symlink_to(foreign,target_is_directory=True)
                    except OSError: print('SKIP: OS denied test symlink creation')
                    else:
                        refused(lambda:action('delete',confirm='yes',delete_name='fixture'),'linked')
                        link.unlink()
                    # A different profile's config referencing this profile must block erasure.
                    orig=(root/'config.yaml').read_bytes(); cc=read_config(root/'config.yaml');cc['editing_v12']={'default_music':str(media)};(root/'config.yaml').write_text(yaml.safe_dump(cc))
                    refused(lambda:action('delete',confirm='yes',delete_name='fixture'),'references');(root/'config.yaml').write_bytes(orig)
                    # A failed filesystem deletion leaves a non-restorable, retryable record.
                    original_unlink=Path.unlink
                    injected=[]
                    def fail_media(path,*args,**kwargs):
                        if path==media:
                            injected.append(path)
                            raise PermissionError('fixture file busy')
                        return original_unlink(path,*args,**kwargs)
                    with patch.object(Path,'unlink',fail_media):
                        refused(lambda:action('delete',confirm='yes',delete_name='fixture'),'file busy')
                    assert injected==[media], 'Expected simulated media failure, not an unrelated file lock'
                    assert configurations(root)['fixture'].name=='config.deleting.yaml' and media.exists()
                    refused(lambda:action('restore',confirm='yes'),'interrupted deletion')
                    action('delete',confirm='yes',delete_name='fixture');assert not media.exists() and not token.exists() and 'fixture' not in configurations(root)
                    assert (foreign/'keep.mp4').read_bytes()==b'keep' and (root/'config.yaml').read_bytes()==other_bytes
                    # Windows-specific real SQLite sharing violation (not just a mock).
                    if os.name=='nt':
                        locked=create_profile(root,'lockedfixture','UC'+'c'*22,base)
                        lc=read_config(locked);m.refresh();action('archive','lockedfixture',confirm='yes')
                        with closing(sqlite3.connect(lc['processing']['database_path'])) as held:
                            held.execute('SELECT COUNT(*) FROM processing_jobs').fetchone()
                            refused(lambda:action('delete','lockedfixture',confirm='yes',delete_name='lockedfixture'),'file busy')
                            assert configurations(root)['lockedfixture'].name=='config.deleting.yaml'
                        action('delete','lockedfixture',confirm='yes',delete_name='lockedfixture')
                        assert 'lockedfixture' not in configurations(root)
                        print('PASS: Windows open SQLite handle refuses deletion and permits retry after close')
                    else: print('SKIP: real Windows SQLite sharing violation (non-Windows)')
                    action('archive','default',confirm='yes');assert not m.apps and configurations(root)['default'].name=='config.archived.yaml'
                    refused(lambda:action('delete','default',confirm='yes',delete_name='default'),'default profile')
                    action('restore','default',confirm='yes');assert m.apps['default'].config['editing_v12']['pause_uploads']
                    print('PASS: archive persistence, restore paused, isolated profile deletion, worker locks, unresolved upload refusal, cross-profile reference refusal, retained default and remote-free operations')
                finally:m.close()
        finally:os.chdir(old)
if __name__=='__main__':main()
