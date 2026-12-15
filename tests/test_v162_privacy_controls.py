"""Offline privacy controls: real profiles and SQLite, no Google calls."""
import copy
import os
import tempfile
from pathlib import Path
from unittest.mock import patch
import yaml
from pipeline.master_dashboard import Master
from pipeline.channel_profiles import create_profile
from pipeline.channel_lifecycle import read_config
from pipeline.channel_connection import receipt_path
from pipeline.privacy_controls import NOTICE_VERSION,notice_status
from pipeline.application_lock import ApplicationLock
from test_v152_channel_lifecycle import refused,port_range
ROOT=Path(__file__).resolve().parents[1]

def main():
    old=Path.cwd()
    with tempfile.TemporaryDirectory() as td:
        root=Path(td);os.chdir(root)
        try:
            base=yaml.safe_load((ROOT/'config.example.yaml').read_text());c=copy.deepcopy(base)
            c['youtube']['expected_channel_id']='UC'+'a'*22;c['orchestrator']['enabled']=False
            (root/'config.yaml').write_text(yaml.safe_dump(c));(root/'config.example.yaml').write_text(yaml.safe_dump(base));(root/'sources.yaml').write_text('version: 1\nsources: []\n')
            default=root/'credentials'/'token.json';default.parent.mkdir();default.write_text('DEFAULT_SECRET')
            p=create_profile(root,'fixture','UC'+'b'*22,base);cfg=read_config(p)
            token=Path(cfg['youtube']['token_path']);token.parent.mkdir(parents=True);token.write_text('FIXTURE_SECRET')
            client=Path(cfg['youtube']['client_secrets']);client.write_text('CLIENT_SECRET')
            playlist=token.with_name('playlist_token.json');playlist.write_text('PLAYLIST_SECRET')
            with patch('pipeline.master_dashboard.start_verification',return_value='offline fixture'):
                m=Master(root,port_range())
                try:
                    a=m.apps['fixture'];receipt=receipt_path(a);receipt.parent.mkdir(parents=True);receipt.write_text('IDENTITY_SECRET')
                    assert 'Privacy &amp; data controls' in m.page()
                    assert 'not yet acknowledged' in notice_status(a.config)
                    def action(s,**kw):return m.action(dict(action=s,profile='fixture',**kw))
                    inv=action('privacy_inventory');assert 'publishing_queue:' in inv and 'SECRET' not in inv
                    refused(lambda:action('privacy_ack'),'confirmation')
                    before=read_config(p);action('privacy_ack',confirm='yes');after=read_config(p)
                    assert after.pop('privacy_notice')['version']==NOTICE_VERSION and after==before
                    assert 'acknowledged' in notice_status(a.config)
                    refused(lambda:action('privacy_disconnect',confirm='yes',disconnect_name='wrong'),'exact profile name')
                    with ApplicationLock(cfg['publishing']['worker_lock']):
                        refused(lambda:action('privacy_disconnect',confirm='yes',disconnect_name='fixture'),'worker is active')
                    assert token.exists() and receipt.exists()
                    # Refuse linked credentials (hard links work on most NTFS fixtures).
                    link=token.with_name('alias.json')
                    try: os.link(token,link)
                    except OSError: print('SKIP: hardlink creation unavailable')
                    else:
                        refused(lambda:action('privacy_disconnect',confirm='yes',disconnect_name='fixture'),'shared')
                        link.unlink()
                    a.verified_channel=cfg['youtube']['expected_channel_id']
                    action('privacy_disconnect',confirm='yes',disconnect_name='fixture')
                    assert not token.exists() and not playlist.exists() and not receipt.exists() and client.read_text()=='CLIENT_SECRET'
                    assert default.read_text()=='DEFAULT_SECRET' and a.verified_channel is None and a.config['editing_v12']['pause_uploads']
                    assert Path(cfg['publishing']['database_path']).exists() and 'fixture' in m.apps
                    action('privacy_disconnect',confirm='yes',disconnect_name='fixture')
                    assert 'acknowledged' in notice_status(read_config(p))
                    print('PASS: affirmative versioned notice, counts-only inventory, safe local disconnect, lock/confirmation checks, credential isolation and retained queues')
                finally:m.close()
        finally:os.chdir(old)
if __name__=='__main__':main()
