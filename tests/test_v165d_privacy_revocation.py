"""Offline tests; never contact Google or touch production credentials."""
import json
import sqlite3
from contextlib import closing
import tempfile
from pathlib import Path
from unittest.mock import Mock, MagicMock
from urllib.error import HTTPError
from urllib.parse import parse_qs
import yaml
from pipeline import privacy_revocation as pr, channel_lifecycle as cl
from pipeline.channel_profiles import create_profile
from pipeline.application_lock import ApplicationLock
from pipeline.privacy_consent import allowed


def refused(fn, phrase):
    try: fn()
    except (ValueError, RuntimeError) as exc: assert phrase.lower() in str(exc).lower(), str(exc)
    else: raise AssertionError('Expected refusal: '+phrase)


def main():
    opener=MagicMock(); response=opener.open.return_value.__enter__.return_value; response.status=200
    assert pr.revoke_token('fixture + token', opener)
    request=opener.open.call_args.args[0]
    assert request.full_url==pr.ENDPOINT and request.get_method()=='POST'
    assert parse_qs(request.data.decode())=={'token':['fixture + token']}
    assert 'fixture' not in request.full_url
    opener.open.side_effect=HTTPError(pr.ENDPOINT,400,'invalid',{},None)
    assert not pr.revoke_token('fake',opener)
    assert pr.NoRedirect().redirect_request(None,None,302,None,None,'https://example.org') is None
    print('PASS: fixed HTTPS endpoint, form body, redirects refused, HTTP failure not treated as success')
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp).resolve(); (root/'clipforge.py').touch()
        (root/'config.yaml').write_text(yaml.safe_dump({'publishing':{'channel_id':'default'}}))
        p=create_profile(root,'fixture','UC'+'a'*22,{},require_consent=True)
        c=cl.read_config(p); token=Path(c['youtube']['token_path']); token.parent.mkdir(parents=True)
        token.write_text(json.dumps({'refresh_token':'fake-upload'}))
        playlist=token.with_name('playlist_token.json'); playlist.write_text(json.dumps({'refresh_token':'fake-playlist'}))
        default=root/'credentials'/'token.json'; default.write_text('untouched')
        receipt=root/'data'/'channel_identity'/'fixture.json'; receipt.parent.mkdir(parents=True); receipt.write_text('{}')
        queue=Path(c['publishing']['database_path']); queue.parent.mkdir(parents=True)
        with closing(sqlite3.connect(queue)) as db:
            db.executescript("CREATE TABLE publishing_queue(id INTEGER PRIMARY KEY,channel_id TEXT,status TEXT); CREATE TABLE analytics_snapshots(id INTEGER PRIMARY KEY,queue_id INTEGER,observed_at TEXT); INSERT INTO publishing_queue VALUES(1,'fixture','uploaded'); INSERT INTO analytics_snapshots VALUES(1,1,'bad');")
            db.commit()
        # Empty fixture database is readable SQLite. Real erasure rejects unresolved uploads.
        configs=cl.configurations(root)
        assert pr.inspect(root,'fixture',c,configs)['upload_token_present']
        with ApplicationLock(root/'data'/'master.lock'):
            refused(lambda: _locked(root), 'running')
        # Invalid second file fails before any network or config change.
        playlist.write_text('not json'); send=Mock(return_value=True)
        refused(lambda:pr.revoke(root,'fixture',p,c,configs,send),'unreadable'); send.assert_not_called()
        playlist.write_text(json.dumps({'refresh_token':'fake-playlist'}))
        send=Mock(side_effect=[True,False])
        with pr.stopped_profiles(root):
            refused(lambda:pr.revoke(root,'fixture',p,c,configs,send),'not fully confirmed')
        assert token.exists() and playlist.exists() and receipt.exists() and queue.exists()
        c=cl.read_config(p); assert not allowed(c) and c['editing_v12']['pause_uploads']
        assert default.read_text()=='untouched'
        send=Mock(return_value=True)
        with pr.stopped_profiles(root): assert pr.revoke(root,'fixture',p,c,configs,send)==2
        assert not token.exists() and not playlist.exists() and not receipt.exists() and queue.exists()
        with closing(sqlite3.connect(queue)) as db:
            assert db.execute('SELECT COUNT(*) FROM analytics_snapshots').fetchone()[0]==0
            assert db.execute('SELECT COUNT(*) FROM publishing_queue').fetchone()[0]==1
        assert default.read_text()=='untouched'
        refused(lambda:pr.erase(root,'default',root/'config.yaml',{},configs),'default')
        refused(lambda:pr.erase(root,'fixture',p,c,configs),'archive')
        p=cl.archive(p)
        with pr.stopped_profiles(root) as configs:
            trees,locks=pr.erase(root,'fixture',p,c,configs)
        cl.remove_empty_trees(trees,locks)
        assert not p.exists() and not queue.exists() and default.read_text()=='untouched'
        assert 'fixture' not in cl.configurations(root)
        print('PASS: lock refusal, preflight, partial revocation preserves tokens, consent withdrawal, success removes tokens only, isolated archived profile erasure, default protection')


def _locked(root):
    with pr.stopped_profiles(root): pass


if __name__=='__main__': main()
