"""Offline integration: actual worker, Google HttpRequest, SQLite, fake transport."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import httplib2
import yaml
from googleapiclient.http import HttpRequest
from pipeline.publishing_worker import PublishingWorker

SESSION = 'https://www.googleapis.com/upload/youtube/v3/videos?upload_id=fixture'
VIDEO_ID = 'abcdefghijk'
DESTINATION = 'fixture-destination'


def main():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        sources = root / 'sources.yaml'
        source = dict(id='fixture', name='Fixture', platform='youtube', enabled=True,
                      channel_id='fixture-channel', reuse_authorized=True)
        def write_sources():
            sources.write_text(yaml.safe_dump({'version': 1, 'sources': [source]}))
        write_sources()
        config = {'publishing': {'enabled': True, 'auto_upload': True,
                    'database_path': str(root/'publishing.db'),
                    'storage_directory': str(root/'store'), 'worker_lock': str(root/'worker.lock'),
                    'retry_delay_seconds': 1, 'upload_interval_hours': 0},
                  'youtube': {'expected_channel_id': DESTINATION, 'made_for_kids': False},
                  'network': {'enabled': False},
                  'source_monitor': {'sources_file': str(sources), 'database_path': str(root/'source.db')}}
        with patch.object(PublishingWorker, 'initialize_logging', lambda self: setattr(self, 'logger', Mock())):
            worker = PublishingWorker(config)
        registry = worker.authorization.registry
        registry.register_source('fixture', 'Fixture', channel_id='fixture-channel')
        url = 'https://www.youtube.com/watch?v=' + VIDEO_ID
        registry.register_video('fixture', VIDEO_ID, url, status='processed')
        path = root/'fixture.mp4'; path.write_bytes(b'fake-media')
        worker.queue.add_clip({'clip_id':'fixture','title':'Fixture','video_path':str(path),'source_url':url}, auto_approve=True)
        qid = worker.queue.get_clips()[0]['id']
        calls = []
        mode = 'interrupt'
        class Transport:
            def request(self, uri, method='GET', body=None, headers=None, **kwargs):
                headers = {k.lower():v for k,v in (headers or {}).items()}
                calls.append((method, headers.get('content-range')))
                if method == 'POST':
                    return httplib2.Response({'status':'200','location':SESSION}), b''
                assert uri == SESSION
                assert worker.recovery.get_state(qid)['session_uri'] == SESSION
                if mode == 'interrupt':
                    raise TimeoutError('simulated lost response')
                assert headers['content-range'] == 'bytes */10'
                return httplib2.Response({'status':'200'}), json.dumps({'id':'ABCDEFGHIJK','status':{'privacyStatus':'private'}}).encode()
        http = Transport()
        class Videos:
            def insert(self, **kwargs):
                assert kwargs['body']['status']['privacyStatus'] == 'private'
                return HttpRequest(http, lambda response, content: json.loads(content),
                    'https://www.googleapis.com/upload/youtube/v3/videos', method='POST',
                    body=json.dumps(kwargs['body']), headers={'content-type':'application/json'}, resumable=kwargs['media_body'])
        class API:
            def videos(self): return Videos()
        worker.uploader.youtube = API()
        worker.uploader.channel = {'channel_id': DESTINATION}
        worker.connect_youtube = Mock(return_value='connected')
        source['reuse_authorized'] = False; write_sources()
        assert worker.process_once(execute=True) == 'authorization_blocked'
        assert not calls and worker.queue.get_clip(qid)['status'] == 'approved'
        print('PASS: unauthorized source never reaches upload')
        source['reuse_authorized'] = True; write_sources()
        assert worker._flow_deferred(qid)
        assert worker.process_once(execute=False) == 'idle'
        assert not calls
        worker._flow_holds[qid] = 0
        assert worker.process_once(execute=False) == 'dry_run'
        assert not calls
        print('PASS: dry run sends no requests')
        assert worker.process_once(execute=True) == 'retry_wait'
        assert calls[0][0] == 'POST' and calls[1][0] == 'PUT'
        assert worker.recovery.get_state(qid)['session_uri'] == SESSION
        print('PASS: session persisted before first media request')
        with worker.recovery.connect() as db:
            db.execute("UPDATE upload_recovery SET next_retry_at=NULL WHERE queue_id=?", (qid,))
        source['reuse_authorized'] = False; write_sources()
        assert worker.process_once(execute=True) == 'authorization_blocked'
        assert len(calls) == 2
        print('PASS: authorization revocation blocks resume')
        source['reuse_authorized'] = True; write_sources()
        assert worker._flow_deferred(qid)
        assert worker.process_once(execute=True) == 'idle'
        assert len(calls) == 2
        worker._flow_holds[qid] = 0
        mode = 'complete'
        assert worker.process_once(execute=True) == 'uploaded'
        assert calls[-1] == ('PUT','bytes */10') and len(calls) == 3
        assert worker.queue.get_clip(qid)['youtube_video_id'] == 'ABCDEFGHIJK'
        assert worker.recovery.get_state(qid)['state'] == 'completed'
        print('PASS: lost completion response recovered without second insertion')
    print('ALL OFFLINE PUBLISHING INTEGRATION CHECKS PASSED')

if __name__ == '__main__': main()
