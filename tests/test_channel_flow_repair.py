"""Offline repros for a live upload gate mismatch and empty channel supply."""
import os
import tempfile
import sqlite3
from contextlib import closing
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import yaml
from pipeline.publishing_worker import PublishingWorker
from pipeline.source_config import SourceConfig
from pipeline.youtube_discovery import YouTubeDiscoveryEngine

ROOT=Path(__file__).resolve().parents[1]
CID='UC'+'x'*22


class Flow(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.addCleanup(os.chdir,Path.cwd())
        os.chdir(td.name)
        self.root=Path(td.name)
        self.cfg=yaml.safe_load((ROOT/'config.example.yaml').read_text(encoding='utf-8-sig'))
        self.cfg['publishing'].update(enabled=True,auto_upload=True,channel_id='alpha')
        self.cfg['youtube']['expected_channel_id']=CID
        self.cfg['editing_v12']=dict(enabled=True,pause_uploads=False,require_manual_review=False)
        self.cfg['automation_policy']=dict(enabled=True,mode='automatic_private')
        self.cfg['source_acquisition']='legacy_development'
        self.cfg['privacy_consent_required']=False
        self.cfg.setdefault('lifecycle',{}).update(cleanup=False,schedule=False)
        self.source=SourceConfig(id='fixture',name='Fixture',channel_id=CID,enabled=True,reuse_authorized=True)

    def worker(self):
        w=PublishingWorker(self.cfg)
        w.live_config_path=self.root/'config.yaml'
        self.save(w)
        for h in list(w.logger.handlers):
            self.addCleanup(h.close)
            self.addCleanup(w.logger.removeHandler,h)
        return w

    def save(self,w):
        w.live_config_path.write_text(yaml.safe_dump(self.cfg),encoding='utf-8')

    def test_relative_paths_keep_gate_open(self):
        w=self.worker()
        self.assertTrue(w.refresh_upload_gate())
        w.check_network=Mock(return_value=True)
        w.uploader=Mock()
        self.assertEqual(w.connect_youtube(),'connected')
        w.uploader.connect.assert_called_once()
        self.cfg['editing_v12']['pause_uploads']=True
        self.save(w)
        self.assertFalse(w.refresh_upload_gate())
        self.cfg['editing_v12']['pause_uploads']=False
        self.save(w)
        self.assertTrue(w.refresh_upload_gate())

    def test_relative_queue_reaches_normal_review(self):
        w=self.worker()
        with patch('pipeline.backlog_quality.promote_pending',return_value=1) as review:
            self.assertEqual(w.review_pending_locally(),1)
            loaded=review.call_args.args[0]
            self.assertEqual(loaded['publishing']['database_path'],str(w.queue.database_path))
            self.cfg['publishing']['database_path']='other.db'
            self.save(w)
            self.assertEqual(w.review_pending_locally(),0)
            self.assertFalse(w.refresh_upload_gate())
            review.assert_called_once()

    def test_source_retry_state_and_stale_gate(self):
        from pipeline.continuous_flow import source_retry_warnings, flow_warnings
        from dataclasses import asdict
        source=self.cfg['source_monitor']
        source.update(enabled=True,sources_file='sources.yaml',database_path='registry.db')
        Path('sources.yaml').write_text(yaml.safe_dump({'version':1,'sources':[asdict(self.source)]}))
        with closing(sqlite3.connect('registry.db')) as con, con:
            con.execute('CREATE TABLE source_retry_states(source_id TEXT,consecutive_failures INTEGER,last_error TEXT,next_retry_at TEXT)')
            con.execute("INSERT INTO source_retry_states VALUES ('fixture',2,'Login required: secret-url','2026-12-18T12:30:00+00:00')")
        warnings=source_retry_warnings(self.cfg)
        self.assertIn('authentication required',warnings[0])
        self.assertNotIn('secret-url',warnings[0])
        with closing(sqlite3.connect('registry.db')) as con, con:
            con.execute('UPDATE source_retry_states SET consecutive_failures=0')
        self.assertEqual(source_retry_warnings(self.cfg),[])
        logdir=Path('logs/orchestrator'); logdir.mkdir(parents=True)
        (logdir/'publishing_worker.log').write_text('Flow publishing: editing_review_pause paused\n')
        (logdir/'source_monitor.log').write_text('Source Fixture failed: Login required\n')
        app=SimpleNamespace(config=self.cfg,pub=self.cfg['publishing'],proc=self.cfg['processing'],
                            processing=SimpleNamespace(database_path='missing.db'),orch={'log_directory':str(logdir)})
        warnings=flow_warnings(app,'running',{}, {},None,{'open':18}, {})
        self.assertFalse(any(w['stage'] in ('Upload / schedule','Source discovery') for w in warnings))

    def test_missing_tab_does_not_lose_valid_videos(self):
        e=YouTubeDiscoveryEngine()
        valid={'channel_id':CID,'entries':[{'id':'abcdefghijk','duration':600}]}
        with patch.object(e,'_extract_tab',side_effect=[valid,RuntimeError('This channel does not have a streams tab')]):
            self.assertEqual([x.video_id for x in e.discover(self.source,discover_livestreams=True)],['abcdefghijk'])

    def test_malformed_single_item_not_whole_source(self):
        e=YouTubeDiscoveryEngine()
        with patch.object(e,'_extract_tab',return_value={'channel_id':CID,'entries':[None,{'id':'abcdefghijk','duration':600}]}):
            self.assertEqual(len(e.discover(self.source)),1)

    def test_preserve_identity_and_failures(self):
        e=YouTubeDiscoveryEngine()
        for result in [RuntimeError('Login required'),RuntimeError('Timeout'),
                       RuntimeError('This channel does not have a videos tab'),{'entries':[None]},
                       {'channel_id':'UC'+'z'*22,'entries':[{'id':'abcdefghijk','channel_id':CID}]}]:
            with self.subTest(result=type(result).__name__),patch.object(e,'_extract_tab',side_effect=[result]):
                with self.assertRaises((RuntimeError,ValueError)):e.discover(self.source)


if __name__=='__main__':unittest.main(verbosity=2)
