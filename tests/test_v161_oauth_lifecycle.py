"""Offline OAuth lifecycle checks; no real consent, Google requests or live data."""
import ast
import json
import sys
import tempfile
import threading
import time
import types
from pathlib import Path
from unittest.mock import Mock, patch

from pipeline.oauth_errors import (AuthFailure, GrantUnavailable, ConnectionBackoff, classify, describe,
                                   refresh_state, http_state, worker_status, MESSAGES)
from pipeline.channel_connection import (start_verification, connection_status,
                                         verified_destination)

ROOT = Path(__file__).resolve().parents[1]


def fail(state):
    return AuthFailure(state)


def checks():
    e = RuntimeError('invalid_grant: private fixture', {'error':'invalid_grant'})
    assert refresh_state(e) == 'reconnect_required'
    assert refresh_state(RuntimeError('temporarily_unavailable')) == 'network_error'
    assert refresh_state(RuntimeError('invalid_client')) == 'oauth_config_error'
    assert refresh_state(RuntimeError('arbitrary secret')) == 'unverified'
    for code,reason,expected in [(403,'quotaExceeded','quota_wait'), (400,'uploadLimitExceeded','quota_wait'),(403,'rateLimitExceeded','rate_limited'),(403,'insufficientPermissions','oauth_config_error'),(503,'backendError','network_error'),(401,'authError','reconnect_required'),(403,'forbidden','api_error')]:
        err=types.SimpleNamespace(resp=types.SimpleNamespace(status=code), content=json.dumps({'error':{'errors':[{'reason':reason}],'message':'private fixture'}}).encode())
        assert http_state(err) == expected
    assert describe(ConnectionError('private fixture'))[0]=='network_error'
    assert 'private fixture' not in describe(RuntimeError('private fixture'))[1]
    g=ConnectionBackoff(); assert g.pending('a',1) is None
    assert g.fail('a','reconnect_required',1)==900
    assert g.pending('a',2)=='reconnect_required' and g.pending('a',901) is None
    assert g.pending('new token',2) is None
    assert g.fail('a','network_error',0)==15 and g.fail('a','network_error',15)==30
    g.clear(); assert g.pending('a',1) is None
    print('PASS: safe OAuth/HTTP classification, backoff, token change and no secret disclosure')


def dashboard_checks():
    with tempfile.TemporaryDirectory() as d:
        root=Path(d); token=root/'token.json';token.write_text(json.dumps({'client_id':'fixture','refresh_token':'private fixture'}))
        app=types.SimpleNamespace(root=root,channel='fixture',config={'youtube':{'expected_channel_id':'UC'+'a'*22,'token_path':'token.json'}},control_lock=threading.RLock())
        def wait():
            end=time.monotonic()+5
            while app.oauth_running and time.monotonic()<end:time.sleep(.01)
            assert not app.oauth_running
        with patch('pipeline.channel_connection.check_remote',return_value={'channel_id':'UC'+'a'*22,'title':'Fixture'}):
            start_verification(app);wait();assert verified_destination(app)
        for state in ('reconnect_required','quota_wait','network_error','oauth_config_error'):
            # Refresh the fixture before each independent failure; a confirmed
            # invalid grant must not leave the cached identity visible.
            with patch('pipeline.channel_connection.check_remote',return_value={'channel_id':'UC'+'a'*22,'title':'Fixture'}):
                start_verification(app);wait();assert verified_destination(app)
            with patch('pipeline.channel_connection.check_remote',side_effect=fail(state)):
                start_verification(app);wait();s=connection_status(app)
                assert s['state']==state and s['last_known']==(state!='reconnect_required') and not s['verified']
                if state=='reconnect_required':
                    assert not (root/'data/channel_identity/fixture.json').exists()
                assert not verified_destination(app) and 'private fixture' not in json.dumps(s)
        with patch('pipeline.channel_connection.check_remote',return_value={'channel_id':'UC'+'b'*22,'title':'Other'}):
            start_verification(app);wait();assert connection_status(app)['state']=='mismatch'
        with patch('pipeline.channel_connection.check_remote',return_value={'channel_id':'UC'+'a'*22,'title':'Fixture'}):
            start_verification(app);wait();assert verified_destination(app)
    print('PASS: real asynchronous dashboard verification, stale identity refused, reconnection restores verified identity')


def worker_checks():
    try:
        from pipeline.publishing_worker import PublishingWorker
        actual=True
    except ImportError:
        # Run the exact methods from the production module without optional SDKs.
        node=next(n for n in ast.parse((ROOT/'pipeline/publishing_worker.py').read_text()).body if isinstance(n,ast.ClassDef) and n.name=='PublishingWorker')
        methods=[n for n in node.body if isinstance(n,ast.FunctionDef) and n.name in ('_connection_key','connect_youtube')]
        ns=dict(globals(),RefreshError=type('RefreshError',(Exception,),{}),HttpError=type('HttpError',(Exception,),{}))
        exec(compile(ast.Module(body=methods,type_ignores=[]),'<worker connection methods>','exec'),ns)
        PublishingWorker=type('FixtureWorker',(),dict(_connection_key=ns['_connection_key'],connect_youtube=ns['connect_youtube'],NETWORK_ERRORS=(ConnectionError,TimeoutError)))
        actual=False
    with tempfile.TemporaryDirectory() as d:
        token=Path(d)/'token.json';token.write_text('fixture')
        a=PublishingWorker.__new__(PublishingWorker);b=PublishingWorker.__new__(PublishingWorker)
        for w in (a,b):
            w.youtube_config={'token_path':str(token),'expected_channel_id':'UC'+'a'*22};w.check_network=Mock(return_value=True);w.uploader=Mock();w.logger=Mock()
        a.uploader.connect.side_effect=fail('reconnect_required')
        assert a.connect_youtube()=='auth_error'
        assert a.connect_youtube()=='auth_error' and a.uploader.connect.call_count==1
        assert b.connect_youtube()=='connected'
        token.write_text('replacement fixture token')
        a.uploader.connect.side_effect=None
        assert a.connect_youtube()=='connected' and a.uploader.connect.call_count==2
        a.uploader.connect.side_effect=fail('quota_wait')
        assert a.connect_youtube()=='api_error' and a.connect_youtube()=='api_error' and a.uploader.connect.call_count==3
    print('PASS: connection failure suppresses repeat requests, other profile independent, changed token clears cooldown'+(' (real worker import)' if actual else ' (production methods; SDK unavailable)'))


def sdk_checks():
    try:
        from google.auth.exceptions import RefreshError
        import pipeline.youtube_auth as auth_module
        from pipeline.youtube_uploader import YouTubeUploader
        actual=True
    except ImportError:
        # Execute the production classes with mocked SDK symbols. No network.
        RefreshError=type('RefreshError',(Exception,),{})
        from pipeline.token_store import acquire_token_lock, inprocess_token_mutex
        auth_module=types.ModuleType('fixture_auth')
        auth_module.__dict__.update(acquire_token_lock=acquire_token_lock, inprocess_token_mutex=inprocess_token_mutex)
        auth_module.__dict__.update(Path=Path,AuthFailure=AuthFailure,GrantUnavailable=GrantUnavailable,refresh_state=refresh_state,
                                    confirmed_grant_loss=lambda err:isinstance(err,RefreshError) and any(isinstance(a,dict) and a.get('error')=='invalid_grant' for a in err.args),
                                    RefreshError=RefreshError,Request=Mock(),Credentials=Mock(),InstalledAppFlow=Mock(),build=Mock())
        node=next(n for n in ast.parse((ROOT/'pipeline/youtube_auth.py').read_text()).body if isinstance(n,ast.ClassDef) and n.name=='YouTubeAuth')
        exec(compile(ast.Module(body=[node],type_ignores=[]),'<production auth class>','exec'),auth_module.__dict__)
        ns=dict(globals(),YouTubeAuth=auth_module.YouTubeAuth)
        node=next(n for n in ast.parse((ROOT/'pipeline/youtube_uploader.py').read_text()).body if isinstance(n,ast.ClassDef) and n.name=='YouTubeUploader')
        exec(compile(ast.Module(body=[node],type_ignores=[]),'<production uploader class>','exec'),ns)
        YouTubeUploader=ns['YouTubeUploader'];actual=False
    with tempfile.TemporaryDirectory() as d:
        root=Path(d);token=root/'token.json';token.write_text('fixture');client=root/'client.json';client.write_text('fixture')
        auth=auth_module.YouTubeAuth(client,token)
        cred=Mock(valid=False,refresh_token='fixture')
        with patch.object(auth_module.Credentials,'from_authorized_user_file',return_value=cred),patch.object(auth_module,'InstalledAppFlow') as flow,patch.object(auth_module,'build',return_value=Mock()) as build,patch.object(auth,'save_credentials') as save:
            cred.refresh.side_effect=RefreshError('invalid_grant',{'error':'invalid_grant'})
            try: auth.authenticate(interactive=False)
            except AuthFailure as err: assert err.state=='reconnect_required'
            else: raise AssertionError('Expected invalid_grant refusal')
            assert not flow.called and not flow.from_client_secrets_file.called and not save.called and not build.called
            cred.refresh.side_effect=RefreshError('temporarily_unavailable',{'error':'temporarily_unavailable'})
            try: auth.authenticate(interactive=True)
            except AuthFailure as err: assert err.state=='network_error'
            else: raise AssertionError('Unexpected consent fallback')
            assert not flow.from_client_secrets_file.called
            cred.refresh.side_effect=RefreshError('invalid_grant',{'error':'invalid_grant'})
            new=Mock(valid=True);flow.from_client_secrets_file.return_value.run_local_server.return_value=new
            auth.authenticate(interactive=True);save.assert_called_once_with(new)
            flow.from_client_secrets_file.return_value.run_local_server.assert_called_once()
        uploader=YouTubeUploader({'expected_channel_id':'UC'+'a'*22});api=Mock();uploader.auth=Mock();uploader.auth.authenticate.return_value=api;uploader.auth.get_channel_info.return_value={'channel_id':'UC'+'b'*22}
        try:uploader.connect()
        except AuthFailure as err:assert err.state=='mismatch'
        else:raise AssertionError('Wrong account accepted')
        api.close.assert_called_once();assert uploader.youtube is None and uploader.channel is None
    print('PASS: mocked refresh/consent, noninteractive refusal, mismatch closes client'+(' (SDK installed)' if actual else ' (production classes; SDK unavailable)'))


if __name__=='__main__':
    checks();dashboard_checks();worker_checks();sdk_checks()
