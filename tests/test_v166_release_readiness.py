"""Offline fixtures: no Google or production access."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime,timezone,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import yaml
import threading
import time
from types import SimpleNamespace
from pipeline.channel_connection import start_verification
from pipeline.oauth_errors import AuthFailure
from pipeline import privacy_consent as pc
from pipeline import playlist_assignment as pa
from pipeline.compliance_maintenance import prune_orphan_analytics
from pipeline.release_readiness import report, token_check, BASE_SCOPES
from pipeline.channel_profiles import create_profile


def main():
    assert pc.allowed({})
    cfg={'source_acquisition':'local_only','privacy_consent_required':False}
    assert not pc.allowed(cfg);pc.acknowledge(cfg);assert pc.allowed(cfg)
    assert not pa.release_scope_allowed(cfg)
    try: pa.auth(cfg)
    except ValueError as e: assert 'Playlist write permission' in str(e)
    else: raise AssertionError('Extra OAuth scope not refused')
    with TemporaryDirectory() as tmp:
        root=Path(tmp).resolve();(root/'clipforge.py').touch()
        default=root/'config.yaml';default.write_text(yaml.safe_dump({'publishing':{'channel_id':'default'}}))
        path=create_profile(root,'fixture','UC'+'a'*22,{'editing_v12':{'playlist_enabled':True,'playlists':{'default':'test'}}},require_consent=True)
        c=yaml.safe_load(path.read_text());assert not c['editing_v12']['playlist_enabled'] and c['editing_v12']['playlists']=={}
        pc.acknowledge(c);path.write_text(yaml.safe_dump(c))
        configs={'default':default,'fixture':path}
        db=Path(c['publishing']['database_path']);db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(db)) as con:
            con.executescript('CREATE TABLE publishing_queue(id INTEGER PRIMARY KEY, channel_id TEXT, status TEXT, youtube_video_id TEXT, source_url TEXT, updated_at TEXT);CREATE TABLE analytics_snapshots(id INTEGER PRIMARY KEY, queue_id INTEGER, observed_at TEXT);CREATE TABLE upload_recovery(queue_id INTEGER PRIMARY KEY, youtube_video_id TEXT, session_uri TEXT);')
            con.execute('INSERT INTO publishing_queue VALUES(1,?,?,?,?,?)',('fixture','uploading','PRIVATE_ID','https://example.org/private',(datetime.now(timezone.utc)-timedelta(days=40)).isoformat()))
            con.execute('INSERT INTO upload_recovery VALUES(1,?,?)',('PRIVATE_ID','https://private-session.invalid/token'))
            for i in (1,999): con.execute('INSERT INTO analytics_snapshots(queue_id,observed_at) VALUES(?,?)',(i,'bad'))
            con.commit()
        token=Path(c['youtube']['token_path']);token.parent.mkdir(parents=True);token.write_text('FAKE_SECRET_NEVER_REPORT')
        assert token_check(root,c)=='not_encrypted'
        with patch('pipeline.release_readiness.encrypted',return_value=True),patch('pipeline.release_readiness.read_token',return_value={'scopes':list(BASE_SCOPES),'refresh_token':'fake'}): assert token_check(root,c)=='protected_expected_scopes'
        with patch('pipeline.release_readiness.encrypted',return_value=True),patch('pipeline.release_readiness.read_token',return_value={'scopes':['unexpected'],'refresh_token':'fake'}): assert token_check(root,c)=='scopes_unconfirmed'
        r=report(root); assert not r['production_ready']; fixture=next(x for x in r['profiles'] if x['profile']=='fixture')
        counts=fixture['counts'];assert counts['unresolved_uploads']==counts['unassigned']==counts['session_rows']==counts['stale_remote_queue_rows']==counts['remote_source_rows']==1, counts
        assert not any(x in json.dumps(r) for x in ('PRIVATE_ID','private-session','FAKE_SECRET_NEVER_REPORT',str(root)))
        assert prune_orphan_analytics(root,'fixture',c,configs)==1
        assert prune_orphan_analytics(root,'fixture',c,configs)==0
        # Same saved grant: temporary failure keeps cache, definitive failure clears it.
        token.write_text(json.dumps({'client_id':'fixture','refresh_token':'fake-grant'}))
        app=SimpleNamespace(root=root,channel='fixture',config=c,control_lock=threading.RLock())
        def verify(failure):
            with patch('pipeline.channel_connection.check_remote',side_effect=failure):
                start_verification(app)
                end=time.monotonic()+5
                while app.oauth_running and time.monotonic()<end: time.sleep(.01)
                assert not app.oauth_running
        verify(ConnectionError('offline'))
        with closing(sqlite3.connect(db)) as con: assert con.execute('SELECT COUNT(*) FROM analytics_snapshots').fetchone()[0]==1
        verify(AuthFailure('reconnect_required'))
        assert app.oauth_state=='reconnect_required' and 'could not be confirmed' not in app.oauth_message
        with closing(sqlite3.connect(db)) as con:
            assert con.execute('SELECT COUNT(*) FROM analytics_snapshots').fetchone()[0]==0
            con.execute('INSERT INTO analytics_snapshots(queue_id,observed_at) VALUES(1,?)',('bad',));con.commit()
        with closing(sqlite3.connect(db)) as con:
            assert con.execute('SELECT COUNT(*) FROM publishing_queue').fetchone()[0]==1
            assert con.execute('SELECT COUNT(*) FROM upload_recovery').fetchone()[0]==1
            assert con.execute('SELECT COUNT(*) FROM analytics_snapshots').fetchone()[0]==1
            con.execute("INSERT INTO publishing_queue(id,channel_id,status) VALUES(2,'foreign','uploaded')");con.commit()
        try: prune_orphan_analytics(root,'fixture',c,configs)
        except ValueError: pass
        else: raise AssertionError('Mixed-owner cleanup allowed')
        foreign=yaml.safe_load(default.read_text());foreign['publishing']['database_path']=str(db);default.write_text(yaml.safe_dump(foreign))
        try: prune_orphan_analytics(root,'fixture',c,configs)
        except ValueError: pass
        else: raise AssertionError('Shared DB cleanup allowed')
    print('PASS: consent bypass prevention, two-scope playlist gate, token scope audit, metadata inventory, secret-free report, orphan cleanup, shared/mixed-owner refusal and preserved upload recovery.')

if __name__=='__main__':main()
