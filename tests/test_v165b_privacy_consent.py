"""Offline tests of local profile-level operational acknowledgement."""
import copy
import os
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import yaml
from pipeline.privacy_consent import accepted, allowed, require, acknowledge, withdraw, NOTICE_VERSION
from pipeline.master_dashboard import Master
from pipeline.channel_lifecycle import read_config
from pipeline.channel_connection import start_verification, connection_status, verified_destination
from pipeline.youtube_schedule_status import ScheduleSnapshot
from pipeline.automation_ui import apply
from pipeline.creator_jobs import CreatorJobs
from pipeline.application_lock import ApplicationLock
from test_v152_channel_lifecycle import refused, port_range
ROOT=Path(__file__).resolve().parents[1]


def policy_checks():
    assert allowed({}) and not accepted({})
    for flag in (True, 'false', None, 0):
        c={'privacy_consent_required':flag}
        assert not allowed(c)
        refused(lambda:require(c),'Privacy acknowledgement required')
        acknowledge(c);assert allowed(c) and accepted(c)
        for bad in ({'version':'old'}, {'acknowledged':False}, {'acknowledged_at':'2099-01-01T00:00:00+00:00'}, {'acknowledged_at':'2025-01-01T00:00:00'}, {'acknowledged_at':None}):
            d=copy.deepcopy(c);d['privacy_notice'].update(bad);assert not allowed(d)
        withdraw(c);assert not allowed(c) and c['editing_v12']['pause_uploads'] and 'privacy_notice' not in c
    print('PASS: version, affirmative boolean, timestamp, malformed flags, withdrawal and legacy compatibility')


def master_checks():
    old=Path.cwd()
    # Exercise the real lock without competing with other suites or a live editor.
    with tempfile.TemporaryDirectory() as td, patch('pipeline.application_lock.resource_path', return_value=Path(td)/'render.lock'):
        root=Path(td);os.chdir(root)
        try:
            template=yaml.safe_load((ROOT/'config.example.yaml').read_text(encoding='utf-8'))
            base=copy.deepcopy(template);base['youtube']['expected_channel_id']='UC'+'a'*22;base['orchestrator']['enabled']=False
            acknowledge(base); (root/'config.yaml').write_text(yaml.safe_dump(base));(root/'config.example.yaml').write_text(yaml.safe_dump(base));(root/'sources.yaml').write_text('version: 1\nsources: []\n')
            with patch('pipeline.channel_connection.check_remote',side_effect=AssertionError('No network in test')) as network, patch('pipeline.youtube_schedule_status.remote_scan',side_effect=AssertionError('No network in test')) as scan:
                m=Master(root,port_range())
                try:
                    m.action(dict(action='create',profile='fixture',channel='UC'+'b'*22,niche='mixed'))
                    a=m.apps['fixture']; p=a.config_path;c=read_config(p)
                    assert c['privacy_consent_required'] is True and 'privacy_notice' not in c and not allowed(c)
                    assert allowed(m.apps['default'].config)
                    assert 'Withdraw acknowledgement' in m.page()
                    def act(action,**kwargs):return m.action(dict(action=action,profile='fixture',**kwargs))
                    assert 'Privacy acknowledgement required' in act('check_oauth')
                    assert connection_status(a)['state']=='consent_required' and verified_destination(a) is None
                    assert 'Privacy acknowledgement required' in ScheduleSnapshot().poll(a)['message']
                    refused(lambda:start_verification(a,interactive=True),'Privacy acknowledgement required')
                    refused(lambda:act('start'),'Privacy acknowledgement required')
                    refused(lambda:act('resume',confirm='yes'),'Privacy acknowledgement required')
                    refused(lambda:apply(a,{'action':'enable_workflow'}),'Privacy acknowledgement required')
                    refused(lambda:CreatorJobs(root,p).submit({}),'Privacy acknowledgement required')
                    refused(lambda:act('privacy_ack'),'confirmation')
                    assert 'publishing_queue:' in act('privacy_inventory')
                    act('privacy_ack',confirm='yes');assert accepted(a.config) and accepted(read_config(p))
                    assert a.config['editing_v12']['pause_uploads'] is True
                    with ApplicationLock(c['publishing']['worker_lock']):
                        refused(lambda:act('privacy_withdraw',confirm='yes'),'worker is active')
                    assert accepted(read_config(p))
                    token=Path(c['youtube']['token_path']);token.parent.mkdir(parents=True,exist_ok=True);token.write_text('fixture-only')
                    act('privacy_withdraw',confirm='yes');assert not allowed(a.config) and token.exists() and a.config['editing_v12']['pause_uploads']
                    assert 'fixture' not in m.desired and allowed(m.apps['default'].config)
                    assert not allowed(read_config(p)) and connection_status(a)['state']=='consent_required'
                    act('privacy_ack',confirm='yes');assert accepted(read_config(p)) and a.config['editing_v12']['pause_uploads']
                    assert network.call_count==scan.call_count==0
                    print('PASS: new Master profiles gated, no inherited consent, blocked start/OAuth/schedule/setup/render/resume, lock-safe withdrawal and explicit re-acknowledgement')
                finally:m.close()
        finally:os.chdir(old)

if __name__=='__main__':policy_checks();master_checks()
