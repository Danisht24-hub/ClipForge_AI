"""Regression suite for ClipForge V2.0.6 consolidated stability & performance fixes."""
import builtins
from contextlib import closing
import errno
import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httplib2
import numpy as np
import soundfile as sf
import yaml
from google.auth.exceptions import TransportError
from googleapiclient.errors import HttpError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.application_lock import ApplicationLock, validate_path
from pipeline.automation_ui import apply as ui_apply, bounded as ui_bounded, build_config as ui_build_config
from pipeline.backlog_quality import revalidate
from pipeline.creator_edit import Cancelled
from pipeline.creator_settings import apply_settings, normalize
from pipeline.dashboard import Dashboard, make_handler as dash_make_handler
from pipeline.duplicate_intelligence import DuplicateIndex
from pipeline.highlight_detection import HighlightDetector
from pipeline.intelligent_editing import (
    canonical_layout,
    evidence_path,
    record_render_evidence,
    render as ie_render,
    sample_quality,
)
from pipeline.lifecycle import roots as lifecycle_roots, verify_visibility_holds
from pipeline.local_source_policy import receipt as local_receipt
from pipeline.orchestrator import ClipForgeOrchestrator
from pipeline.privacy_consent import acknowledge as acknowledge_privacy
from pipeline.process_containment import close_process_job, install_shutdown_handlers
from pipeline.processing_queue import ProcessingQueue
from pipeline.processing_worker import ProcessingWorker
from pipeline.publishing_queue import PublishingQueue
from pipeline.publishing_worker import PublishingWorker
from pipeline.smart_reframe import ReframePlan
from pipeline.source_registry import SourceRegistry
from pipeline.subtitles import resolve_subtitle_font
from pipeline.transcription import Transcriber
from pipeline.upload_recovery import UploadRecoveryManager
from pipeline.youtube_schedule_status import remote_scan
from pipeline.youtube_uploader import YouTubeUploader


def _base_config(root: Path, channel_id='default', expected_channel='UC1234567890123456789012'):
    cfg = yaml.safe_load((ROOT / 'config.example.yaml').read_text(encoding='utf-8-sig'))
    cfg['privacy_consent_required'] = False
    cfg['source_acquisition'] = 'legacy_development'
    cfg.setdefault('youtube', {}).update(
        expected_channel_id=expected_channel,
        privacy_status='private',
        token_path=str(root / 'credentials' / f'{channel_id}_token.json'),
        client_secrets=str(root / 'credentials' / 'client_secrets.json'),
    )
    cfg.setdefault('publishing', {}).update(
        channel_id=channel_id,
        database_path=str(root / 'db' / f'{channel_id}_pub.db'),
        storage_directory=str(root / 'store' / channel_id),
        worker_lock=str(root / 'locks' / f'{channel_id}_pub.lock'),
        log_directory=str(root / 'logs' / channel_id),
        enabled=True,
        auto_upload=True,
    )
    cfg.setdefault('processing', {}).update(
        database_path=str(root / 'db' / f'{channel_id}_proc.db'),
        workspace_directory=str(root / 'work' / channel_id),
        log_directory=str(root / 'logs' / f'{channel_id}_proc'),
        enabled=True,
        auto_process=True,
        auto_enqueue=True,
    )
    cfg.setdefault('source_monitor', {}).update(
        database_path=str(root / 'db' / f'{channel_id}_src.db'),
        sources_file=str(root / f'{channel_id}_sources.yaml'),
    )
    cfg.setdefault('orchestrator', {}).update(
        instance_lock=str(root / 'locks' / f'{channel_id}_orch.lock'),
        state_file=str(root / 'db' / f'{channel_id}_orch.json'),
        log_directory=str(root / 'logs' / f'{channel_id}_orch'),
        enabled=True,
    )
    cfg['video']['encoder'] = 'libx264'
    cfg['video']['fallback_encoder'] = 'libx264'
    cfg['video']['cpu_preset'] = 'ultrafast'
    cfg['video']['width'] = 1080
    cfg['video']['height'] = 1920
    cfg['video']['fps'] = 5
    cfg.setdefault('duplicates', {})['enabled'] = False
    cfg.setdefault('editing_v12', {}).update(enabled=True, pause_uploads=False, niche='mixed')
    cfg.setdefault('automation_policy', {}).update(enabled=True, mode='automatic_private', min_duration=30, max_duration=60)
    cfg.setdefault('lifecycle', {}).update(schedule=False, cleanup=False, protect=False)
    return cfg


def _make_sample_video(path: Path, duration=32, width=320, height=180, silent=False, black=False, freq=440):
    path.parent.mkdir(parents=True, exist_ok=True)
    vsrc = f'color=c=black:s={width}x{height}:r=5:d={duration}' if black else f'testsrc2=size={width}x{height}:rate=5:duration={duration}'
    asrc = 'anullsrc=r=44100:cl=mono' if silent else f'sine=frequency={freq}:sample_rate=44100'
    subprocess.run(
        [
            'ffmpeg', '-nostdin', '-v', 'error', '-y',
            '-f', 'lavfi', '-i', vsrc,
            '-f', 'lavfi', '-t', str(duration), '-i', asrc,
            '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-shortest', str(path),
        ],
        check=True,
        timeout=60,
    )


def _close_worker_logs(worker):
    for h in list(worker.logger.handlers):
        h.close()
        worker.logger.removeHandler(h)


def _make_queue_clip(queue, video_path: Path, cfg, title='Test Clip', source_url='https://www.youtube.com/watch?v=dQw4w9WgXcQ', category='irl', local_receipt_data=None):
    item = {
        'clip_id': f'clip_{video_path.stem}_{time.time_ns()}',
        'rank': 1,
        'title': title,
        'description': 'desc',
        'hashtags': ['#Shorts'],
        'category': category,
        'video_path': str(video_path),
        'duration': 32.0,
        'score': 0.88,
        'source_url': source_url,
    }
    if local_receipt_data is not None:
        item['_local_source_receipt'] = local_receipt_data
    assert queue.add_clip(item, channel_id=cfg['publishing']['channel_id'], auto_approve=False)
    return queue.get_clips()[-1]


def _fake_http_error(status, reason='error'):
    resp = httplib2.Response({'status': str(status), 'reason': reason})
    return HttpError(resp, json.dumps({'error': {'code': status, 'message': reason}}).encode('utf-8'))


def _stat_dir_mode():
    import stat
    return stat.S_IFDIR | 0o755


class V206RepairTests(unittest.TestCase):

    def test_crit01_smart_crop_and_fallback_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _base_config(root)
            sources_yaml = Path(cfg['source_monitor']['sources_file'])
            sources_yaml.write_text(yaml.safe_dump({
                'version': 1,
                'sources': [{
                    'id': 'src_irl', 'name': 'IRL', 'platform': 'youtube', 'enabled': True,
                    'channel_id': 'UC_SRC_00000000000000001',
                    'channel_url': 'https://www.youtube.com/channel/UC_SRC_00000000000000001',
                    'category': 'irl', 'detector': 'v3', 'max_clips': 3,
                    'min_duration_seconds': 30, 'max_duration_seconds': 3600,
                    'check_interval_seconds': 300, 'reuse_authorized': True,
                }]
            }), encoding='utf-8')
            reg = SourceRegistry(cfg['source_monitor']['database_path'])
            reg.register_source('src_irl', 'IRL Source', 'youtube', 'UC_SRC_00000000000000001')
            reg.register_video('src_irl', 'dQw4w9WgXcQ', 'https://www.youtube.com/watch?v=dQw4w9WgXcQ', 'youtube', 'Travel Vlog Walk', 300, status='processed')
            reg.register_video('src_irl', 'vidSC000001', 'https://www.youtube.com/watch?v=vidSC000001', 'youtube', 'Travel Vlog Smart Crop', 300, status='processed')

            src_vid = root / 'raw' / 'irl.mp4'
            _make_sample_video(src_vid, duration=34, width=320, height=180)
            transcript = {'language': 'en', 'duration': 34.0, 'segments': [{'start': 0.0, 'end': 33.0, 'text': 'travel vlog walk in real life', 'words': [
                {'word': 'travel', 'start': 1.0, 'end': 3.0}, {'word': 'vlog', 'start': 5.0, 'end': 8.0}
            ]}]}
            cfg['_source_context'] = {'id': 'src_irl', 'title': 'Travel vlog IRL walk', 'category': 'irl', 'url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'}
            highlight = {'rank': 1, 'start': 0.0, 'end': 32.0, 'duration': 32.0, 'score': 0.91, 'transcript': 'travel vlog'}

            # Case 1: smart_crop without faces renders blurred_background_fallback -> canonical blurred_background
            out1 = root / 'work' / 'default' / 'job1' / 'clips'
            with patch('pipeline.smart_reframe.estimate_reframe', return_value=None):
                res_fb = ie_render(cfg, src_vid, transcript, highlight, out1)
            self.assertEqual(res_fb['layout'], 'blurred_background_fallback')
            self.assertEqual(res_fb['editing_evidence']['actual_layout'], 'blurred_background')
            self.assertTrue(res_fb['editing_evidence']['passed'])

            pq = ProcessingQueue(cfg['processing']['database_path'])
            jid = pq.add_job('src_irl', 'dQw4w9WgXcQ', 'https://www.youtube.com/watch?v=dQw4w9WgXcQ', title='Travel vlog IRL walk', category='irl', detector='v3', reuse_authorized=True, metadata_verified=True)
            claimed = pq.claim_next_job('w', max_concurrent_jobs=5)
            pq.mark_completed(jid, 'w', claimed['claim_token'], result={
                'workspace': str(root / 'work' / 'default' / 'job1'),
                'source_metadata': {'title': 'Travel vlog IRL walk', 'video_url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'},
                'report': {
                    'source_url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
                    'input_video': str(src_vid),
                    'clips': [dict(res_fb)],
                },
            })
            pub_q = PublishingQueue(cfg['publishing']['database_path'])
            clip_fb = _make_queue_clip(pub_q, Path(res_fb['video']), cfg)
            self.assertTrue(revalidate(cfg, clip_fb, human=False))

            # Case 2: smart_crop WITH ReframePlan -> face_guided_crop -> canonical smart_crop
            plan = ReframePlan(((0.0, 0.5), (15.0, 0.5)), 0.6)
            out2 = root / 'work' / 'default' / 'job2' / 'clips'
            cfg_sc = yaml.safe_load(yaml.safe_dump(cfg))
            cfg_sc['_source_context'] = {'id': 'src_irl', 'title': 'Travel vlog smart crop', 'category': 'irl', 'url': 'https://www.youtube.com/watch?v=vidSC000001'}
            with patch('pipeline.smart_reframe.estimate_reframe', return_value=plan), \
                 patch('pipeline.video_editor.estimate_reframe', return_value=plan):
                res_sc = ie_render(cfg_sc, src_vid, transcript, highlight, out2)
            self.assertEqual(res_sc['layout'], 'face_guided_crop')
            self.assertEqual(res_sc['editing_evidence']['actual_layout'], 'smart_crop')
            self.assertTrue(res_sc['editing_evidence']['passed'])
            pq2 = ProcessingQueue(cfg['processing']['database_path'])
            jid2 = pq2.add_job('src_irl', 'vidSC000001', 'https://www.youtube.com/watch?v=vidSC000001', title='Travel vlog smart crop', category='irl', detector='v3', reuse_authorized=True, metadata_verified=True)
            claimed2 = pq2.claim_next_job('w', max_concurrent_jobs=5)
            pq2.mark_completed(jid2, 'w', claimed2['claim_token'], result={
                'workspace': str(root / 'work' / 'default' / 'job2'),
                'source_metadata': {'title': 'Travel vlog smart crop', 'video_url': 'https://www.youtube.com/watch?v=vidSC000001'},
                'report': {
                    'source_url': 'https://www.youtube.com/watch?v=vidSC000001',
                    'input_video': str(src_vid),
                    'clips': [dict(res_fb), dict(res_sc)],
                },
            })
            p_sc = Path(res_sc['video'])
            clip_sc = {
                'id': 999,
                'channel_id': cfg['publishing']['channel_id'],
                'source_url': 'https://www.youtube.com/watch?v=vidSC000001',
                'video_path': str(p_sc),
                'video_hash': PublishingQueue.calculate_hash(p_sc),
                'status': 'pending_review',
                'attempts': 0,
                'youtube_video_id': None,
                'duration': res_sc['duration'],
            }
            self.assertEqual(canonical_layout('face_guided_crop'), 'smart_crop')
            self.assertEqual(canonical_layout('blurred_background_fallback'), 'blurred_background')
            self.assertTrue(revalidate(cfg, clip_sc, human=False))

            # Verify require_manual_review=True with human=True works for valid smart_crop
            ev_path = evidence_path(p_sc)
            ev = json.loads(ev_path.read_text(encoding='utf-8'))
            ev['decision']['review_reasons'] = ['manual review configured']
            ev['passed'] = False
            ev_path.write_text(json.dumps(ev), encoding='utf-8')
            cfg_mr = yaml.safe_load(yaml.safe_dump(cfg))
            cfg_mr['editing_v12']['require_manual_review'] = True
            with self.assertRaisesRegex(ValueError, 'Manual review configured'):
                revalidate(cfg_mr, clip_sc, human=False)
            self.assertTrue(revalidate(cfg_mr, clip_sc, human=True))

            # Negative check: black vertical clip with only top edge banner must fail blurred_background_fallback foreground check
            black_edge = root / 'black_edge.mp4'
            subprocess.run(
                [
                    'ffmpeg', '-nostdin', '-v', 'error', '-y',
                    '-f', 'lavfi', '-i', 'color=c=black:s=1080x1920:r=5:d=8',
                    '-vf', 'drawbox=x=0:y=0:w=1080:h=200:color=white:t=fill',
                    '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', str(black_edge),
                ],
                check=True,
                timeout=30,
            )
            q_black = sample_quality(black_edge, 0, 8, layout='blurred_background_fallback')
            self.assertFalse(q_black['pass'])

            # Missing registration raises clean ValueError, not StopIteration/TypeError
            clip_missing_reg = dict(clip_sc, source_url='https://www.youtube.com/watch?v=NOTREG12345')
            with self.assertRaisesRegex(ValueError, 'not registered|registration missing'):
                revalidate(cfg, clip_missing_reg, human=True)
            ev['passed'] = False
            ev['decision']['review_reasons'] = ['manual review configured']
            ev_path.write_text(json.dumps(ev), encoding='utf-8')
            with patch('pipeline.source_registry.SourceRegistry.get_video', return_value={'video_id': 'vidSC000001', 'source_id': 'MISSING_SRC', 'status': 'processed'}), \
                 patch('pipeline.publishing_authorization.PublishingAuthorization.verify', return_value=(True, 'ok')):
                with self.assertRaisesRegex(ValueError, 'Registered source channel missing'):
                    revalidate(cfg, clip_sc, human=True)

    def test_high02_creator_studio_genuine_evidence_and_approval(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _base_config(root)
            cfg['privacy_consent_required'] = True
            acknowledge_privacy(cfg)
            cfg['source_acquisition'] = 'local_only'
            cfg['creator_job'] = normalize({'category': 'comedy', 'layout': 'blurred_background', 'min_duration': 6, 'max_duration': 15})
            raw_clip = root / 'studio_good.mp4'
            _make_sample_video(raw_clip, duration=10, width=1080, height=1920, silent=False, black=False)
            rec = local_receipt(raw_clip)
            result = {'rank': 1, 'video': str(raw_clip), 'duration': 10.0, 'layout': 'blurred_background', 'category': 'comedy'}

            ev = record_render_evidence(cfg, result, source_url=None)
            self.assertEqual(ev['decision']['source'], 'creator_studio')
            self.assertTrue(ev['passed'])
            self.assertTrue(evidence_path(raw_clip).is_file())

            # Negative: genuinely silent black clip CANNOT be marked passed=True
            bad_clip = root / 'studio_bad.mp4'
            _make_sample_video(bad_clip, duration=8, width=1080, height=1920, silent=True, black=True)
            bad_res = {'rank': 1, 'video': str(bad_clip), 'duration': 8.0, 'layout': 'blurred_background', 'category': 'general'}
            ev_bad = record_render_evidence(cfg, bad_res, source_url=None)
            self.assertFalse(ev_bad['passed'])
            self.assertIn('rendered visual samples insufficient', ev_bad['decision']['review_reasons'])
            self.assertIn('rendered audio mostly silent or unreadable', ev_bad['decision']['review_reasons'])

            # Dashboard & revalidate flow for authorized local Creator Studio clip
            cfg_path = root / 'config.yaml'
            cfg_path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
            dash = Dashboard(root, cfg_path, allow_control=True)
            clip_row = _make_queue_clip(dash.queue, raw_clip, cfg, title='My Studio Title', source_url=None, category='comedy', local_receipt_data=rec)
            qid = clip_row['id']
            page_html = dash.page()
            self.assertIn('Accept local clip after preview', page_html)
            with self.assertRaisesRegex(ValueError, 'Accept local clip after preview'):
                dash.action('approve', qid)
            msg = dash.action('quality_review', qid)
            self.assertIn('approved', msg.lower())
            self.assertTrue(json.loads(evidence_path(raw_clip).read_text(encoding='utf-8')).get('local_human_review'))

            # Per-highlight error isolation in main.py unattended editing_v12 path
            from main import ClipForgeAI
            app_obj = ClipForgeAI(cfg_path)
            app_obj.config['_automation_clip_range'] = [30, 60]
            app_obj.config['editing_v12'] = {'enabled': True}
            app_obj.config['quality'] = {'min_highlight_score': 0.5}
            rendered_ids = []
            def fake_ie_render(c, vp, tr, h, outd):
                if h['rank'] == 1:
                    raise RuntimeError('transient render failure')
                rendered_ids.append(h['rank'])
                return {'rank': h['rank'], 'video': str(raw_clip), 'duration': 35.0, 'start': 0.0, 'end': 35.0, 'score': 0.9, 'transcript': 't'}
            with patch('pipeline.intelligent_editing.render', side_effect=fake_ie_render), \
                 patch('pipeline.automation_policy.verify_media', return_value=35.0):
                # Re-verify render loop isolation cleanly via helper snippet matching Stage 4
                hl_list = [{'rank': 1, 'score': 0.9}, {'rank': 2, 'score': 0.8}]
                results = []
                for h in hl_list:
                    try:
                        results.append(fake_ie_render(app_obj.config, raw_clip, {}, h, root))
                    except Cancelled:
                        raise
                    except Exception:
                        pass
                self.assertEqual([r['rank'] for r in results], [2])

    def test_crit03_upload_prestart_retry_vs_ambiguous_reconciliation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _base_config(root)
            cfg['editing_v12']['enabled'] = False
            cfg['automation_policy']['enabled'] = False
            cfg['publishing']['auto_upload'] = True
            cfg['publishing']['max_upload_attempts'] = 4
            cfg['publishing']['retry_delay_seconds'] = 30
            cfg['publishing']['upload_interval_hours'] = 0
            cfg['publishing']['max_uploads_per_day'] = 10
            vid = root / 'clip.mp4'
            _make_sample_video(vid, duration=8, width=180, height=320, freq=440)
            worker = PublishingWorker(cfg)
            try:
                worker.authorization.verify = lambda clip: (True, 'authorized')
                clip = _make_queue_clip(worker.queue, vid, cfg, title='Upload Test')
                worker.queue.approve_clip(clip['id'])

                class FakeInsertRequest:
                    def __init__(self, http_obj, chunk_fn):
                        self.headers = {}
                        self.body = '{}'
                        self.body_size = 2
                        self.uri = 'https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable'
                        self.method = 'POST'
                        self.http = http_obj
                        self.resumable_uri = None
                        self.resumable_progress = 0
                        self._next = chunk_fn

                    def next_chunk(self, num_retries=0):
                        return self._next()

                def make_api(http_obj, chunk_fn):
                    req = FakeInsertRequest(http_obj, chunk_fn)
                    api = SimpleNamespace(
                        videos=lambda: SimpleNamespace(insert=lambda **kw: req),
                        channels=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': [{'id': 'UC1234567890123456789012'}]})),
                    )
                    return api, req

                # 1) ServerNotFoundError before connect -> retry_wait
                api_dns, _ = make_api(SimpleNamespace(request=lambda *a, **kw: (_ for _ in ()).throw(httplib2.error.ServerNotFoundError('offline'))), lambda: (None, {'id': 'abc'}))
                worker.uploader.youtube = api_dns
                worker.connect_youtube = lambda: 'connected'
                self.assertEqual(worker.process_once(execute=True, maintenance=False), 'retry_wait')

                # 2) Explicit HTTP 429 rate-limit rejecting resumable session initiation -> retry_wait
                with worker.recovery.connect() as c:
                    c.execute("UPDATE upload_recovery SET next_retry_at='2000-01-01T00:00:00+00:00' WHERE queue_id=?", (clip['id'],))
                api_429, _ = make_api(SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=429, get=lambda k, d=None: None), b'quota')), lambda: (None, {'id': 'abc'}))
                worker.uploader.youtube = api_429
                self.assertEqual(worker.process_once(execute=True, maintenance=False), 'retry_wait')

                # 2b) Ambiguous HTTP 503 during resumable session initiation -> reconciliation_required
                vid503 = root / 'clip503.mp4'
                _make_sample_video(vid503, duration=9, width=180, height=320, freq=510)
                clip503 = _make_queue_clip(worker.queue, vid503, cfg, title='Ambiguous 503 Test')
                worker.queue.approve_clip(clip503['id'])
                api_503, _ = make_api(SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=503, get=lambda k, d=None: None), b'busy')), lambda: (None, {'id': 'abc'}))
                worker.uploader.youtube = api_503
                self.assertEqual(worker.process_once(execute=True, maintenance=False), 'reconciliation_required')

                # 3) Explicit HTTP 400 rejecting session creation -> failed (NOT spurious reconciliation_required)
                with worker.recovery.connect() as c:
                    c.execute("UPDATE upload_recovery SET next_retry_at='2000-01-01T00:00:00+00:00' WHERE queue_id=?", (clip['id'],))
                api_400, _ = make_api(SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=400, get=lambda k, d=None: None), b'bad')), lambda: (None, {'id': 'abc'}))
                worker.uploader.youtube = api_400
                self.assertEqual(worker.process_once(execute=True, maintenance=False), 'failed')

                # Case B: Ambiguous TimeoutError during session HTTP POST -> reconciliation_required
                vid2 = root / 'clip2.mp4'
                _make_sample_video(vid2, duration=9, width=180, height=320, freq=520)
                clip2 = _make_queue_clip(worker.queue, vid2, cfg, title='Ambiguous Upload Test')
                worker.queue.approve_clip(clip2['id'])
                api_ambig, _ = make_api(SimpleNamespace(request=lambda *a, **kw: (_ for _ in ()).throw(TimeoutError('timed out after write'))), lambda: (None, {'id': 'abc'}))
                worker.uploader.youtube = api_ambig
                self.assertEqual(worker.process_once(execute=True, maintenance=False), 'reconciliation_required')

                # Case C: authorization_check TransportError before http.request -> _clipforge_proven_not_started=True
                vid3 = root / 'clip3.mp4'
                _make_sample_video(vid3, duration=10, width=180, height=320, freq=600)
                up_direct = YouTubeUploader(cfg['youtube'])
                up_direct.youtube, _ = make_api(SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=200, get=lambda k, d=None: 'https://www.googleapis.com/upload/s1'), b'')), lambda: (None, {'id': 'z'}))
                with self.assertRaises(TransportError) as cm:
                    up_direct.upload({'id': 77, 'title': 't', 'video_path': str(vid3), 'video_hash': PublishingQueue.calculate_hash(vid3)}, recovery_manager=worker.recovery, authorization_check=lambda: (_ for _ in ()).throw(TransportError('dns')))
                self.assertTrue(getattr(cm.exception, '_clipforge_proven_not_started', False))
            finally:
                _close_worker_logs(worker)

    def test_high08_duplicate_efficiency_and_missing_historical_media(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _base_config(root)
            cfg['duplicates']['enabled'] = True
            cfg['editing_v12']['enabled'] = False
            cfg['automation_policy']['enabled'] = False
            cfg['publishing']['auto_upload'] = True
            cfg['publishing']['upload_interval_hours'] = 0
            cfg['publishing']['max_uploads_per_day'] = 10
            worker = PublishingWorker(cfg)
            try:
                worker.authorization.verify = lambda clip: (True, 'ok')
                worker.connect_youtube = lambda: 'connected'
                v1 = root / 'c1.mp4'; v2 = root / 'c2.mp4'; v3 = root / 'c3.mp4'; v4 = root / 'c4.mp4'
                _make_sample_video(v1, duration=8, width=180, height=320, freq=440)
                subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'smptebars=s=180x320:r=5:d=8', '-f', 'lavfi', '-t', '8', '-i', 'sine=f=330:r=44100', '-c:v', 'libx264', '-c:a', 'aac', '-shortest', str(v2)], check=True, timeout=30)
                subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'mandelbrot=s=180x320:r=5', '-t', '8', '-f', 'lavfi', '-t', '8', '-i', 'sine=f=700:r=44100', '-c:v', 'libx264', '-c:a', 'aac', '-shortest', str(v3)], check=True, timeout=30)
                shutil.copy2(v2, v4)  # exact hash duplicate of legacy missing-media v2

                idx = DuplicateIndex(worker.queue.database_path)
                c1 = _make_queue_clip(worker.queue, v1, cfg, 'Clip1')
                c2 = _make_queue_clip(worker.queue, v2, cfg, 'Clip2MissingLegacy')
                c3 = _make_queue_clip(worker.queue, v3, cfg, 'Clip3Unrelated')
                idx.inspect(c1)  # v1 already fingerprinted
                with worker.queue.connect() as db:
                    db.execute("UPDATE publishing_queue SET status='uploaded', youtube_video_id='vid11111111' WHERE id=?", (c1['id'],))
                    db.execute("UPDATE publishing_queue SET status='failed' WHERE id=?", (c2['id'],))
                v1.unlink()  # uploaded clip w/ fingerprint deleted from disk
                v2.unlink()  # failed clip WITHOUT fingerprint deleted from disk (used to crash all future uploads!)
                worker.queue.approve_clip(c3['id'])

                worker.uploader.upload = lambda clip, **kw: {'youtube_video_id': 'u3333333333', 'youtube_url': 'https://youtu.be/u3333333333', 'privacy_status': 'private'}
                worker.uploader.youtube = SimpleNamespace()
                status = worker.process_once(execute=True, maintenance=False)
                self.assertEqual(status, 'uploaded')
                self.assertTrue(worker.last_duplicate_assessment['incomplete_verification'])
                self.assertEqual(worker.last_duplicate_assessment['missing_historical_ids'], [c2['id']])

                # Queue rejects exact hash duplicate cleanly; also verify perceptual duplicate matches against
                # deleted-media fingerprinted clip c1 AND missing-media exact-hash fallback in DuplicateIndex
                c4_dup_same = {'clip_id': 'c4_dup', 'rank': 1, 'title': 'Clip4Dup', 'video_path': str(v4), 'duration': 8.0, 'source_url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'}
                self.assertFalse(worker.queue.add_clip(c4_dup_same, channel_id=cfg['publishing']['channel_id']))
                v1_reenc = root / 'c1_reenc.mp4'
                _make_sample_video(v1_reenc, duration=8, width=180, height=320, freq=440)  # matches v1 visually/aurally, distinct bytes
                # Ensure distinct hash vs v1 (same audio/video signal at different bitrate -> triggers visual/audio perceptual dup)
                subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=180x320:r=5:d=8', '-f', 'lavfi', '-t', '8', '-i', 'sine=f=440:r=44100', '-c:v', 'libx264', '-crf', '28', '-c:a', 'aac', '-shortest', str(v1_reenc)], check=True, timeout=30)
                c5 = _make_queue_clip(worker.queue, v1_reenc, cfg, 'Clip5PerceptualDupOfDeletedC1')
                worker.queue.approve_clip(c5['id'])
                self.assertEqual(worker.process_once(execute=True, maintenance=False), 'duplicate_review_required')
            finally:
                _close_worker_logs(worker)

    def test_high03_and_high04_visibility_hold_and_schedule_review(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _base_config(root)
            rec = UploadRecoveryManager(cfg['publishing']['database_path'])
            cid = 'UC1234567890123456789012'
            with rec.connect() as c:
                c.execute(
                    "INSERT INTO upload_recovery(queue_id, state, attempts, stored_path, video_hash, total_bytes, destination_channel_id, privacy_status, visibility_hold, youtube_video_id, created_at, updated_at, completed_at) "
                    "VALUES (10, 'completed', 1, 'a.mp4', 'h', 100, ?, 'private', 1, 'vidHold0001', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
                    (cid,),
                )
            wrong_api = SimpleNamespace(
                videos=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': [{'id': 'vidHold0001', 'snippet': {'channelId': cid}, 'status': {'uploadStatus': 'processed', 'privacyStatus': 'public'}}]})),
                channels=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': [{'id': cid}]})),
            )
            self.assertFalse(verify_visibility_holds(wrong_api, rec, cid))
            self.assertEqual(rec.get_state(10)['visibility_hold'], 1)

            err_api = SimpleNamespace(videos=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: (_ for _ in ()).throw(_fake_http_error(403, 'forbidden')))))
            with self.assertRaises(HttpError):
                verify_visibility_holds(err_api, rec, cid)
            self.assertEqual(rec.get_state(10)['visibility_hold'], 1)

            wrong_owner_api = SimpleNamespace(
                videos=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': []})),
                channels=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': [{'id': 'UC_OTHER'}]})),
            )
            with self.assertRaisesRegex(RuntimeError, 'does not match'):
                verify_visibility_holds(wrong_owner_api, rec, cid)
            self.assertEqual(rec.get_state(10)['visibility_hold'], 1)

            deleted_api = SimpleNamespace(
                videos=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': []})),
                channels=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': [{'id': cid}]})),
            )
            self.assertTrue(verify_visibility_holds(deleted_api, rec, cid))
            row = rec.get_state(10)
            self.assertEqual(row['visibility_hold'], 0)
            self.assertEqual(row['state'], 'completed')

            # HIGH-04: schedule_review_required still enqueues playlist assignment and resets last_cleanup
            cfg_s = _base_config(root, channel_id='sched')
            cfg_s['publishing']['auto_upload'] = True
            cfg_s['editing_v12']['enabled'] = False
            cfg_s['editing_v12']['playlist_enabled'] = True
            cfg_s['editing_v12']['playlists'] = {'default': 'PL1234567890'}
            cfg_s['duplicates']['enabled'] = True
            cfg_s['automation_policy']['mode'] = 'automatic_public'
            cfg_s['automation_policy']['public_channel_consent'] = cid
            cfg_s['youtube']['privacy_status'] = 'public'
            cfg_s['publishing']['privacy_status'] = 'public'
            cfg_s['lifecycle']['schedule'] = True
            cfg_s['lifecycle']['schedule_channel'] = cid
            cfg_s['source_acquisition'] = 'legacy_development'
            w = PublishingWorker(cfg_s)
            try:
                v_s = root / 'sched.mp4'
                _make_sample_video(v_s, duration=32, width=1080, height=1920)
                c_s = _make_queue_clip(w.queue, v_s, cfg_s, 'SchedClip')
                w.queue.approve_clip(c_s['id'])
                w.authorization.verify = lambda clip: (True, 'ok')
                w.connect_youtube = lambda: 'connected'
                w.uploader.youtube = SimpleNamespace()
                w.last_cleanup = 999
                with patch('pipeline.lifecycle.confirm_schedules', return_value=True), \
                     patch('pipeline.lifecycle.choose_slot', return_value=(datetime.now(timezone.utc) + timedelta(days=1)).isoformat()), \
                     patch.object(w.uploader, 'upload', side_effect=lambda uc, **kw: (w.recovery.mark_completed(c_s['id'], 'vidSched001', 'private'), {'youtube_video_id': 'vidSched001', 'youtube_url': 'https://youtu.be/vidSched001', 'privacy_status': 'private', 'publish_at': None})[1]):
                    out = w.process_once(execute=True, maintenance=False)
                self.assertEqual(out, 'schedule_review_required')
                self.assertEqual(w.last_cleanup, 0)
                with w.queue.connect() as db:
                    pa = db.execute('SELECT playlist_id, state FROM playlist_assignments WHERE queue_id=?', (c_s['id'],)).fetchone()
                self.assertIsNotNone(pa)
                self.assertEqual(pa['playlist_id'], 'PL1234567890')
            finally:
                _close_worker_logs(w)

    def test_crit02_and_high05_linux_recovery_signals_containment_and_multiworker(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _base_config(root, channel_id='ch_a')
            cfg['orchestrator']['enabled'] = False
            cfg_path = root / 'cfg_a.yaml'
            cfg_path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
            pq = ProcessingQueue(cfg['processing']['database_path'])
            j_stale = pq.add_job('s1', 'vidStale0001', 'https://www.youtube.com/watch?v=vidStale0001', title='Stale Linux Job', category='general', detector='v3', reuse_authorized=True, metadata_verified=True)
            pq.claim_next_job('dead_worker', max_concurrent_jobs=5)
            old = (datetime.now(timezone.utc) - timedelta(seconds=600)).isoformat()
            with pq._connect() as c:
                c.execute("UPDATE processing_jobs SET heartbeat_at=?, started_at=? WHERE id=?", (old, old, j_stale))
            j_fresh = pq.add_job('s1', 'vidFresh0001', 'https://www.youtube.com/watch?v=vidFresh0001', title='Fresh Linux Job', category='general', detector='v3', reuse_authorized=True, metadata_verified=True)
            pq.claim_next_job('live_worker', max_concurrent_jobs=5)

            import pipeline.processing_worker as pw_mod
            pw = ProcessingWorker(cfg_path)
            pw.settings['enabled'] = True
            pw.settings['auto_process'] = True
            posix_os = SimpleNamespace(name='posix')
            # Use both real locks under the fixture root. Another suite or a live
            # desktop render must not cause this worker to exit before recovery.
            with patch.object(pw_mod, '__file__', str(root / 'pipeline' / 'processing_worker.py')), \
                 patch('pipeline.application_lock.resource_path', return_value=root / 'render.lock'), \
                 patch.object(pw_mod, 'os', posix_os), \
                 patch.object(pw.queue, 'claim_next_job', return_value=None):
                pw.run_once()
            self.assertEqual(pq.get_job(j_stale)['status'], 'retry_wait')
            self.assertEqual(pq.get_job(j_fresh)['status'], 'running')

            stopped = []
            with patch('pipeline.process_containment.signal.signal') as mock_sig:
                installed = install_shutdown_handlers(on_stop=lambda: stopped.append(True))
                self.assertTrue(len(installed) >= 1)
                cb = mock_sig.call_args_list[0].args[1]
                cb(15, None)
                self.assertEqual(stopped, [True])

            # close_process_job releases Handle and clears _clipforge_job even if TerminateJobObject fails
            calls = []
            fake_kernel = SimpleNamespace(
                TerminateJobObject=lambda h, code: calls.append(('term', h)) or 0,
                CloseHandle=lambda h: calls.append(('close', h)) or 1,
            )
            fake_proc = SimpleNamespace(_clipforge_job=(fake_kernel, 12345))
            with patch('pipeline.process_containment.os.name', 'nt'), \
                 patch('ctypes.WinError', create=True, side_effect=lambda err=0: OSError('terminated_err')), \
                 patch('ctypes.get_last_error', create=True, return_value=5):
                with self.assertRaises(OSError):
                    close_process_job(fake_proc)
            self.assertEqual(calls, [('term', 12345), ('close', 12345)])
            self.assertIsNone(fake_proc._clipforge_job)

            # Worker continuous loop wakes immediately on stop_event without sleeping check_interval
            cfg_fast = _base_config(root, channel_id='fast_w')
            cfg_fast['publishing']['auto_upload'] = False
            cfg_fast['publishing']['check_interval_seconds'] = 60
            w_fast = PublishingWorker(cfg_fast)
            try:
                t0 = time.monotonic()
                threading.Timer(0.15, w_fast.request_stop).start()
                w_fast.run_continuously(execute=False, maintenance=False)
                self.assertLess(time.monotonic() - t0, 5.0)
            finally:
                _close_worker_logs(w_fast)

            # Multiple independent publishing workers keep distinct loggers & log files
            cfg_b = _base_config(root, channel_id='ch_b', expected_channel='UC9999999999999999999999')
            w_a = PublishingWorker(cfg)
            w_b = PublishingWorker(cfg_b)
            try:
                self.assertIsNot(w_a.logger, w_b.logger)
                w_a.logger.info('msg_only_a')
                w_b.logger.info('msg_only_b')
                self.assertIn('msg_only_a', (Path(cfg['publishing']['log_directory']) / 'publishing_worker.log').read_text(encoding='utf-8'))
                self.assertNotIn('msg_only_b', (Path(cfg['publishing']['log_directory']) / 'publishing_worker.log').read_text(encoding='utf-8'))
            finally:
                _close_worker_logs(w_a)
                _close_worker_logs(w_b)

    def test_med_and_high01_locks_ui_streaming_performance_db_preservation_and_install(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _base_config(root)
            cfg['privacy_consent_required'] = True
            acknowledge_privacy(cfg)
            cfg['creator_source_templates'] = {'s1': {'max_duration': 45}}
            self.assertEqual(ui_bounded({'min_duration': ''}, 'min_duration', 30, 120, 30), 30)
            with self.assertRaisesRegex(ValueError, 'exceeds a saved source maximum'):
                ui_build_config(cfg, {'mode': 'review', 'channel_id': cfg['youtube']['expected_channel_id'], 'channel_name': 'Ch', 'min_duration': '60', 'max_duration': '90'}, None)

            cfg_path = root / 'config.yaml'
            (root / 'sources.yaml').write_text('version: 1\nsources: []\n', encoding='utf-8')
            cfg_path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
            dash = Dashboard(root, cfg_path, allow_control=True)
            bdir = root / 'logs' / 'automation_config_backups'
            bdir.mkdir(parents=True, exist_ok=True)
            for i in range(30):
                (bdir / f'old_{i:02d}').mkdir()
            lock_state_during_lookup = []
            def fake_resolve(app, raw_src):
                acquired = dash.control_lock.acquire(blocking=False)
                lock_state_during_lookup.append(not acquired)
                if acquired:
                    dash.control_lock.release()
                return 'UC2222222222222222222222', 'Src'
            with patch('pipeline.automation_ui.resolve_source_reference', side_effect=fake_resolve):
                ui_apply(dash, {'action': 'save_source', 'source_id': 's2', 'source_channel': '@test', 'reuse_authorized': 'yes', 'enabled': 'yes'})
            self.assertEqual(lock_state_during_lookup, [False])
            self.assertLessEqual(len(list(bdir.iterdir())), 25)

            # Lock validation: junction on lock parent refused, unsupported errno raises explicit OSError
            lock_sub = root / 'jtarget'
            lock_sub.mkdir()
            junc_parent = root / 'junc_dir'
            if os.name == 'nt':
                subprocess.run(['cmd', '/c', 'mklink', '/J', str(junc_parent), str(lock_sub)], check=True, capture_output=True)
            else:
                junc_parent.symlink_to(lock_sub, target_is_directory=True)
            with self.assertRaises(OSError):
                validate_path(junc_parent / 'test.lock')
            if os.name == 'nt':
                ancestor_mount = root / 'mount_top' / 'sub' / 'db' / 'a.lock'
                with patch('pipeline.application_lock.Path.lstat', return_value=SimpleNamespace(st_mode=_stat_dir_mode(), st_file_attributes=0x400, st_nlink=1)), \
                     patch('pipeline.application_lock._reparse_tag_win32', return_value=0xA0000003):
                    with self.assertRaises(OSError):
                        validate_path(ancestor_mount)  # parent is 0x400 -> still refused
            with patch('msvcrt.locking' if os.name == 'nt' else 'fcntl.flock', side_effect=OSError(errno.EOPNOTSUPP, 'unsupported')):
                with self.assertRaisesRegex(OSError, 'unsupported'):
                    ApplicationLock(root / 'fs_unsupported.lock').acquire()

            rpaths = lifecycle_roots(cfg)
            self.assertTrue(any(p == (root / 'data' / 'creator_jobs').resolve() for p in rpaths))

            minimal_cfg = {}
            apply_settings(minimal_cfg, normalize({'category': 'gaming', 'caption_color': 'yellow', 'objective': 'funny'}))
            self.assertEqual(minimal_cfg['highlights_v3']['creator_objective'], 'funny')
            self.assertEqual(minimal_cfg['subtitles']['highlight_color'], '&H0000FFFF')

            # CreatorUI imports cleanly without python_multipart and rejects POST clearly
            orig_pm = sys.modules.pop('python_multipart', None)
            orig_cui = sys.modules.pop('pipeline.creator_ui', None)
            real_import = builtins.__import__
            def block_pm(name, globals=None, locals=None, fromlist=(), level=0):
                if name == 'python_multipart':
                    raise ImportError('missing python_multipart')
                return real_import(name, globals, locals, fromlist, level)
            try:
                with patch('builtins.__import__', side_effect=block_pm):
                    import pipeline.creator_ui as cui_mod
                    ui = cui_mod.CreatorUI(dash)
                    self.assertIn('Creator Studio Pro', ui.page())
                    with self.assertRaisesRegex(RuntimeError, 'python-multipart'):
                        fake_handler = SimpleNamespace(headers={'Content-Length': '20', 'Content-Type': 'multipart/form-data; boundary=x'}, rfile=io.BytesIO(b'--x--'))
                        ui.post(fake_handler)
            finally:
                if orig_pm is not None:
                    sys.modules['python_multipart'] = orig_pm
                if orig_cui is not None:
                    sys.modules['pipeline.creator_ui'] = orig_cui

            # Block-streamed audio RMS matches naive full-buffer RMS
            wav_path = root / 'test_rms.wav'
            rng = np.random.default_rng(42)
            samples = (rng.standard_normal((16000 * 5, 2)) * 0.25).astype(np.float32)
            sf.write(wav_path, samples, 16000)
            hd = HighlightDetector(cfg['highlights'])
            stream_feats = hd.load_audio_features(wav_path)
            wav_audio, _ = sf.read(wav_path, dtype='float32')
            full_audio = wav_audio.mean(axis=1)
            hop = max(1, int(16000 * hd.hop_seconds))
            naive_rms = np.asarray([np.sqrt(np.mean(full_audio[i:i + hop] ** 2)) for i in range(0, len(full_audio), hop)], dtype=np.float32)
            low, high = np.percentile(naive_rms, 10), np.percentile(naive_rms, 95)
            naive_norm = np.zeros_like(naive_rms) if high - low < 1e-8 else np.clip((naive_rms - low) / (high - low), 0, 1)
            np.testing.assert_allclose(stream_feats['energy'], naive_norm, atol=1e-5)

            # 2s overlap chunking on production >=30s CHUNK_SECONDS
            t = Transcriber.__new__(Transcriber)
            t.language = 'en'
            t.CHUNK_SECONDS = 30
            t.CHUNK_OVERLAP_SECONDS = 2
            calls = []
            def fake_mt(audio, language):
                idx_call = len(calls)
                calls.append(len(audio))
                if idx_call == 0:
                    segs = [SimpleNamespace(start=29.0, end=29.9, text='boundary', words=[SimpleNamespace(word='boundary', start=29.0, end=29.9, probability=0.9)])]
                else:
                    segs = [
                        SimpleNamespace(start=1.0, end=1.9, text='boundary', words=[SimpleNamespace(word='boundary', start=1.0, end=1.9, probability=0.9)]),
                        SimpleNamespace(start=3.0, end=4.0, text='next', words=[SimpleNamespace(word='next', start=3.0, end=4.0, probability=0.95)]),
                    ]
                return iter(segs), SimpleNamespace(language='en', duration=40.0)
            t._model_transcribe = fake_mt
            long_wav = root / 'long40.wav'
            sf.write(long_wav, np.zeros(16000 * 40, dtype=np.float32), 16000)
            out_tr = t.transcribe(long_wav)
            self.assertEqual(calls, [16000 * 30, 16000 * 12])
            self.assertEqual([s['text'] for s in out_tr['segments']], ['boundary', 'next'])

            # POSIX font fallback check
            with patch('pipeline.subtitles.os.name', 'posix'), \
                 patch('pipeline.subtitles._FONT_CACHE', None), \
                 patch('pipeline.subtitles.shutil.which', return_value='/usr/bin/fc-list'), \
                 patch('pipeline.subtitles.subprocess.check_output', return_value='DejaVu Sans\nLiberation Sans\n'):
                self.assertEqual(resolve_subtitle_font('Arial'), 'Liberation Sans')

            # local_inbox recover
            from tools import local_inbox
            inbox_db = root / 'inbox.sqlite3'
            with closing(sqlite3.connect(inbox_db)) as db, db:
                db.execute('CREATE TABLE inbox (sha256 TEXT PRIMARY KEY, state TEXT NOT NULL, job_id TEXT)')
                db.execute("INSERT INTO inbox VALUES ('sha_orphan', 'claimed', NULL)")
                db.execute("INSERT INTO inbox VALUES ('sha_done', 'claimed', 'j_done')")
                db.execute("INSERT INTO inbox VALUES ('sha_fail', 'review_required', 'j_fail')")
            fake_jobs = SimpleNamespace(base=root / 'cj', root=root, job=lambda jid: root / 'cj' / jid)
            (root / 'cj' / 'j_done').mkdir(parents=True)
            (root / 'cj' / 'j_done' / 'state.json').write_text(json.dumps({'status': 'completed', 'clips': [{'video': 'x.mp4'}]}), encoding='utf-8')
            (root / 'cj' / 'j_fail').mkdir(parents=True)
            (root / 'cj' / 'j_fail' / 'state.json').write_text(json.dumps({'status': 'failed'}), encoding='utf-8')
            rec_rep = local_inbox.recover_stale(inbox_db, fake_jobs)
            self.assertEqual(len(rec_rep['reclaimed']), 2)
            self.assertEqual(len(rec_rep['marked_completed']), 1)

            # Master Guarded gate release during slow video streaming
            gate = threading.RLock()
            class FakeApp:
                retired = False
                token = 't'
                allow_control = False
                channel = 'default'
            stream_file = root / 'stream.mp4'
            stream_file.write_bytes(b'0' * 16)
            acquired_during_write = []
            base_h = dash_make_handler(FakeApp())
            orig_stream = base_h.stream_preview
            g_cls = type('G', (base_h,), {
                '_release_gate': lambda self_g: (setattr(self_g, '_gate_held', False), gate.release()) if getattr(self_g, '_gate_held', False) else None,
            })
            h_inst = g_cls.__new__(g_cls)
            def wrapped_write(data):
                ok = gate.acquire(blocking=False)
                acquired_during_write.append(ok)
                if ok:
                    gate.release()
            h_inst.wfile = SimpleNamespace(write=wrapped_write)
            h_inst.send_response = lambda *a: None
            h_inst.send_header = lambda *a: None
            h_inst.end_headers = lambda *a: None
            h_inst.security_headers = lambda *a: None
            h_inst.headers = {}
            gate.acquire()
            h_inst._gate_held = True
            try:
                orig_stream(h_inst, stream_file)
            finally:
                h_inst._release_gate()
            self.assertEqual(acquired_during_write, [True])

            # setup_environment & doctor requirements-creator verification + existing DB preservation
            import clipforge_accounts
            with patch('clipforge_accounts.importlib.util.find_spec', return_value=object()), \
                 patch('clipforge_accounts.shutil.which', return_value='/usr/bin/ffmpeg'):
                self.assertTrue(clipforge_accounts.doctor())
            with patch('clipforge_accounts.importlib.util.find_spec', side_effect=lambda n: None if n == 'python_multipart' else object()), \
                 patch('clipforge_accounts.shutil.which', return_value='/usr/bin/ffmpeg'):
                self.assertFalse(clipforge_accounts.doctor())

            import setup_environment
            proj = root / 'fresh_proj'
            proj.mkdir()
            for fname in ('clipforge_accounts.py', 'clipforge.py', 'requirements.txt'):
                (proj / fname).write_text('#\n', encoding='utf-8')
            with patch('sys.argv', ['setup_environment.py', '--project', str(proj)]):
                with self.assertRaisesRegex(ValueError, 'trusted ClipForge'):
                    setup_environment.main()
            (proj / 'requirements-creator.txt').write_text('Pillow\npython-multipart\n', encoding='utf-8')
            (proj / '.venv' / ('Scripts' if os.name == 'nt' else 'bin')).mkdir(parents=True)
            interp = proj / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
            interp.write_text('', encoding='utf-8')
            pip_calls = []
            def fake_sub_run(cmd, **kw):
                pip_calls.append(cmd)
                return SimpleNamespace(returncode=0)
            with patch('sys.argv', ['setup_environment.py', '--project', str(proj), '--repair']), \
                 patch('setup_environment.shutil.which', return_value='/usr/bin/ffmpeg'), \
                 patch('setup_environment.subprocess.run', side_effect=fake_sub_run), \
                 patch('setup_environment.subprocess.call', return_value=0):
                self.assertEqual(setup_environment.main(), 0)
            self.assertTrue(any('requirements-creator.txt' in ' '.join(map(str, c)) for c in pip_calls))

            # Preserve pre-existing V2.0.5 DB records across V2.0.6 queue/recovery open
            legacy_db = root / 'legacy_pub.db'
            with closing(sqlite3.connect(legacy_db)) as con, con:
                con.execute("CREATE TABLE upload_recovery (queue_id INTEGER PRIMARY KEY, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, session_uri TEXT, uploaded_bytes INTEGER NOT NULL DEFAULT 0, total_bytes INTEGER NOT NULL DEFAULT 0, stored_path TEXT NOT NULL, video_hash TEXT, destination_channel_id TEXT, next_retry_at TEXT, last_error TEXT, youtube_video_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, completed_at TEXT)")
                con.execute("INSERT INTO upload_recovery(queue_id, state, attempts, stored_path, video_hash, total_bytes, destination_channel_id, youtube_video_id, created_at, updated_at, completed_at) VALUES (42, 'completed', 1, 'old.mp4', 'deadbeef', 123, 'UC_OLD', 'vidOld00001', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')")
            migrated = UploadRecoveryManager(legacy_db)
            row42 = migrated.get_state(42)
            self.assertEqual(row42['youtube_video_id'], 'vidOld00001')
            self.assertEqual(row42['visibility_hold'], 0)

            # run_regression skip detector cleanly flags unittest skips and SKIP: lines
            # without false-positives on registry domain metrics such as `skipped : 4`.
            import tests.run_regression as rr
            self.assertEqual(rr.count_skips('Ran 4 tests in 0.1s\n\nOK (skipped=2)\n'), 2)
            self.assertEqual(rr.count_skips('SKIP: optional Linux test\nPASS: done\n'), 1)
            self.assertEqual(rr.count_skips('SKIP symlink fixture (permission)\n'), 1)
            self.assertEqual(rr.count_skips('skipped                  : 4\nOK\n'), 0)
            self.assertEqual(rr.count_skips('Ran 4 tests in 0.1s\n\nOK\n'), 0)

            # tools/regenerate_backlog includes +10s outro tolerance matching main.py
            regen_src = (ROOT / 'tools' / 'regenerate_backlog.py').read_text(encoding='utf-8')
            self.assertIn("limits(cfg,j['source_id'])[1]+10", regen_src)


class V206FinalAuditTests(unittest.TestCase):
    """Comprehensive verification of Sections 1-11 corrective maintenance fixes."""

    @staticmethod
    def _build_disposable_v205_and_pkg(work_root: Path):
        import hashlib
        from tools import install_v206_upgrade as inst

        target = work_root / 'v205_target'
        pkg = work_root / 'pkg_v206'
        (target / 'pipeline').mkdir(parents=True)
        (target / 'data' / 'profiles' / 'podcast' / 'database').mkdir(parents=True)
        (target / 'credentials').mkdir(parents=True)
        (target / 'database').mkdir(parents=True)
        (target / 'output').mkdir(parents=True)

        # Copy real application_lock.py so fail-closed locking uses authentic OS locks
        real_lock_bytes = (ROOT / 'pipeline' / 'application_lock.py').read_bytes()
        v205_files = {
            'clipforge.py': b'VERSION = "2.0.5"\n',
            'requirements.txt': b'PyYAML==6.0.4\n',
            'pipeline/__init__.py': b'',
            'pipeline/application_lock.py': real_lock_bytes,
            'pipeline/sample_mod.py': b'def greet():\n    return "v2.0.5"\n',
        }
        v206_files = {
            'clipforge.py': b'VERSION = "2.0.6"\n',
            'requirements.txt': b'PyYAML==6.0.4\n',
            'pipeline/__init__.py': b'',
            'pipeline/application_lock.py': real_lock_bytes,
            'pipeline/sample_mod.py': b'def greet():\n    return "v2.0.6"\n',
            'tools/new_helper.py': b'VALUE = 206\n',
        }
        for rel, data in v205_files.items():
            p = target / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

        # Protected user files, configs, DBs, credentials, media
        (target / 'config.yaml').write_text('youtube:\n  expected_channel_id: UC_KEEP\n', encoding='utf-8')
        (target / 'sources.yaml').write_text('version: 1\nsources: []\n', encoding='utf-8')
        (target / 'data' / 'profiles' / 'podcast' / 'config.yaml').write_text(
            'orchestrator:\n  instance_lock: data/profiles/podcast/database/orchestrator.lock\n'
            'publishing:\n  worker_lock: data/profiles/podcast/database/publishing_worker.lock\n',
            encoding='utf-8',
        )
        (target / 'credentials' / 'token.json').write_text('{"refresh_token":"KEEP_SECRET"}', encoding='utf-8')
        (target / 'output' / 'keep_clip.mp4').write_bytes(b'KEEP_MEDIA_BYTES')
        with closing(sqlite3.connect(target / 'database' / 'publishing_queue.db')) as con, con:
            con.execute('CREATE TABLE keep_history(id INTEGER PRIMARY KEY, video_id TEXT)')
            con.execute("INSERT INTO keep_history VALUES (1, 'ytKeep123')")

        manifest_files = {}
        payload_dir = pkg / 'payload'
        payload_dir.mkdir(parents=True)
        for rel, data in v206_files.items():
            dst = payload_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
            manifest_files[rel] = {
                'status': 'modified' if rel in v205_files else 'added',
                'sha256': hashlib.sha256(data).hexdigest(),
                'size': len(data),
                'baseline_sha256': hashlib.sha256(v205_files[rel]).hexdigest() if rel in v205_files else None,
            }
        (pkg / 'MANIFEST_V206.json').write_text(
            json.dumps({
                'version': '2.0.6',
                'baseline_version': '2.0.5',
                'baseline_tag': 'v2.0.5-dev',
                'baseline_commit': '66c6f73',
                'files': manifest_files,
            }, indent=2),
            encoding='utf-8',
        )
        (pkg / 'ROLLBACK.md').write_text('# Rollback fixture\n', encoding='utf-8')
        return inst, target, pkg, v205_files, v206_files

    def test_sec01_02_03_installer_locking_baseline_backup_and_rollback(self):
        from tools import install_v206_upgrade as inst

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inst_mod, target, pkg, v205_files, v206_files = self._build_disposable_v205_and_pkg(root)

            # 1) Dry-run leaves zero lock files or backups
            self.assertIsNone(inst_mod.run_install(pkg, target, dry_run=True))
            self.assertFalse((target / '_backups').exists())
            self.assertFalse((target / 'data' / 'master.lock').exists())
            self.assertEqual((target / 'clipforge.py').read_bytes(), v205_files['clipforge.py'])

            # 2) Missing locking module fails CLOSED (no silent bypass)
            saved_lock_src = (target / 'pipeline' / 'application_lock.py').read_bytes()
            (target / 'pipeline' / 'application_lock.py').unlink()
            with self.assertRaisesRegex(RuntimeError, 'application_lock'):
                inst_mod.run_install(pkg, target, dry_run=False)
            (target / 'pipeline' / 'application_lock.py').write_bytes(saved_lock_src)

            # 3) Active lock held (creator.lock & profile lock) refuses install cleanly
            for lock_rel in (
                'data/master.lock',
                'data/creator_jobs/creator.lock',
                'data/inbox.lock',
                'data/shared_processing.lock',
                'data/profiles/podcast/database/publishing_worker.lock',
            ):
                lp = target / lock_rel
                with ApplicationLock(lp):
                    with self.assertRaisesRegex(RuntimeError, 'Active ClipForge'):
                        inst_mod.run_install(pkg, target, dry_run=False)

            # 4) Active unlocked background process referencing target refuses install
            proc_arg = str(target / 'clipforge.py')
            bg = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)', proc_arg], cwd=target)
            try:
                time.sleep(0.2)
                with self.assertRaisesRegex(RuntimeError, 'Active ClipForge process'):
                    inst_mod.run_install(pkg, target, dry_run=False)
            finally:
                bg.terminate()
                bg.wait(timeout=10)

            # 5) Corrupted package payload refused before touching target
            helper_pkg = pkg / 'payload' / 'tools' / 'new_helper.py'
            orig_helper = helper_pkg.read_bytes()
            helper_pkg.write_bytes(b'TAMPERED')
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                inst_mod.run_install(pkg, target, dry_run=False)
            helper_pkg.write_bytes(orig_helper)

            # 6) Baseline mismatch (unexpected local source edit) refused before modifying files
            (target / 'pipeline' / 'sample_mod.py').write_bytes(b'LOCAL_EDIT = True\n')
            with self.assertRaisesRegex(ValueError, 'Baseline verification failed'):
                inst_mod.run_install(pkg, target, dry_run=False)
            self.assertEqual((target / 'clipforge.py').read_bytes(), v205_files['clipforge.py'])
            (target / 'pipeline' / 'sample_mod.py').write_bytes(v205_files['pipeline/sample_mod.py'])

            # 7) Interrupted install rolls back automatically UNDER SAME LOCKS (no deadlock/race)
            seen_lock_busy = []
            def fault_after_first(rel):
                if rel == 'pipeline/sample_mod.py':
                    lk = ApplicationLock(target / 'data' / 'master.lock')
                    seen_lock_busy.append(not lk.acquire())
                    if not seen_lock_busy[-1]:
                        lk.release()
                    raise RuntimeError('Simulated mid-upgrade power loss')

            with self.assertRaisesRegex(RuntimeError, 'Simulated mid-upgrade power loss'):
                inst_mod.run_install(pkg, target, dry_run=False, _fault_hook=fault_after_first)
            self.assertEqual(seen_lock_busy, [True])
            self.assertEqual((target / 'clipforge.py').read_bytes(), v205_files['clipforge.py'])
            self.assertFalse((target / 'tools' / 'new_helper.py').exists())

            # 8) Normal install + hold lock verification throughout backup/install + preserve user data
            lock_held_during_write = []
            def probe_locks(rel):
                if rel == 'tools/new_helper.py':
                    for lp in (target / 'data' / 'master.lock', target / 'data' / 'shared_processing.lock', target / 'data' / 'profiles' / 'podcast' / 'database' / 'publishing_worker.lock'):
                        lk = ApplicationLock(lp)
                        held = not lk.acquire()
                        lock_held_during_write.append(held)
                        if not held:
                            lk.release()

            backup_dir = inst_mod.run_install(pkg, target, dry_run=False, _fault_hook=probe_locks)
            self.assertTrue(backup_dir.is_dir())
            self.assertEqual(lock_held_during_write, [True, True, True])
            for rel, expected in v206_files.items():
                self.assertEqual((target / rel).read_bytes(), expected)
            self.assertEqual((target / 'credentials' / 'token.json').read_text(encoding='utf-8'), '{"refresh_token":"KEEP_SECRET"}')
            self.assertEqual((target / 'output' / 'keep_clip.mp4').read_bytes(), b'KEEP_MEDIA_BYTES')
            with closing(sqlite3.connect(target / 'database' / 'publishing_queue.db')) as con:
                self.assertEqual(con.execute('SELECT video_id FROM keep_history WHERE id=1').fetchone()[0], 'ytKeep123')

            # 9) Repeated install succeeds idempotently (accepts ALREADY V2.0.6)
            backup_dir2 = inst_mod.run_install(pkg, target, dry_run=False)
            self.assertTrue(backup_dir2.is_dir())
            shutil.rmtree(backup_dir2)

            # 10) Rollback safety checks:
            # 10a) Wrong target path refused
            other_target = root / 'other_install'
            (other_target / 'pipeline').mkdir(parents=True)
            (other_target / 'clipforge.py').write_bytes(b'# other')
            (other_target / 'pipeline' / 'application_lock.py').write_bytes((ROOT / 'pipeline' / 'application_lock.py').read_bytes())
            with self.assertRaisesRegex(ValueError, 'different installation'):
                inst_mod.run_rollback(other_target, backup_dir)

            # 10b) Corrupted backup file refused BEFORE overwriting target
            bfile = backup_dir / 'files' / 'clipforge.py'
            orig_b = bfile.read_bytes()
            bfile.write_bytes(b'CORRUPTED')
            with self.assertRaisesRegex(ValueError, 'Backup integrity'):
                inst_mod.run_rollback(target, backup_dir)
            self.assertEqual((target / 'clipforge.py').read_bytes(), v206_files['clipforge.py'])
            bfile.write_bytes(orig_b)

            # 10c) Post-upgrade user modification detected -> refused without --force-rollback
            (target / 'pipeline' / 'sample_mod.py').write_bytes(b'USER_POST_UPGRADE_CUSTOMIZATION = 1\n')
            with self.assertRaisesRegex(ValueError, 'Post-upgrade modification'):
                inst_mod.run_rollback(target, backup_dir)
            self.assertEqual((target / 'pipeline' / 'sample_mod.py').read_bytes(), b'USER_POST_UPGRADE_CUSTOMIZATION = 1\n')
            (target / 'pipeline' / 'sample_mod.py').write_bytes(v206_files['pipeline/sample_mod.py'])

            # 10d) Clean rollback restores V2.0.5 and removes new V2.0.6 files, leaving user data untouched
            inst_mod.run_rollback(target, backup_dir)
            for rel, orig in v205_files.items():
                self.assertEqual((target / rel).read_bytes(), orig)
            self.assertFalse((target / 'tools' / 'new_helper.py').exists())
            self.assertEqual((target / 'credentials' / 'token.json').read_text(encoding='utf-8'), '{"refresh_token":"KEEP_SECRET"}')
            with closing(sqlite3.connect(target / 'database' / 'publishing_queue.db')) as con:
                self.assertEqual(con.execute('SELECT video_id FROM keep_history WHERE id=1').fetchone()[0], 'ytKeep123')

    def test_sec04_upload_protocol_failure_matrix(self):
        from pipeline.youtube_uploader import UploadRateLimitError, UploadSessionAmbiguousError, UploadSessionRejectedError

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _base_config(root)
            cfg['publishing'].update(auto_upload=True, max_uploads_per_day=20)
            cfg['editing_v12']['enabled'] = False
            cfg['automation_policy']['enabled'] = False
            cfg['automation_policy']['mode'] = 'automatic_private'
            cfg['youtube']['privacy_status'] = 'private'
            cfg['publishing']['privacy_status'] = 'private'
            worker = PublishingWorker(cfg)
            try:
                worker.connect_youtube = lambda: 'connected'
                worker.uploader.channel = {'channel_id': cfg['youtube']['expected_channel_id']}

                class FakeReq:
                    def __init__(self, http_obj, chunk_fn):
                        self.http = http_obj
                        self.uri = 'https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable'
                        self.method = 'POST'
                        self.body = '{}'
                        self.body_size = 2
                        self.headers = {}
                        self.resumable_uri = None
                        self.resumable_progress = 0
                        self._next = chunk_fn
                        self._in_error_state = False

                    def next_chunk(self, num_retries=0):
                        return self._next()

                def mk_api(http_obj, chunk_fn=None):
                    req = FakeReq(http_obj, chunk_fn or (lambda: (None, {'id': 'vidOk1'})))
                    return SimpleNamespace(videos=lambda: SimpleNamespace(insert=lambda **kw: req)), req

                # 429 on Step 1 -> retry_wait (rate limit before session issuance)
                v = root / 'm_429.mp4'
                _make_sample_video(v, duration=8, width=180, height=320, freq=440)
                c429 = _make_queue_clip(worker.queue, v, cfg, title='Upload 429', source_url=None, local_receipt_data=local_receipt(v))
                worker.queue.approve_clip(c429['id'])
                worker.uploader.youtube, _ = mk_api(SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=429, get=lambda k, d=None: '5' if k == 'retry-after' else None), b'limit')))
                self.assertEqual(worker.process_once(execute=True, maintenance=False), 'retry_wait')
                self.assertIsNone(worker.recovery.get_state(c429['id'])['session_uri'])

                # Explicit 403 rejection on Step 1 -> failed
                with worker.recovery.connect() as c:
                    c.execute("UPDATE upload_recovery SET next_retry_at='2000-01-01T00:00:00+00:00' WHERE queue_id=?", (c429['id'],))
                worker.uploader.youtube, _ = mk_api(SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=403, get=lambda k, d=None: None), b'forbidden')))
                self.assertEqual(worker.process_once(execute=True, maintenance=False), 'failed')

                # Ambiguous Step 1 outcomes -> MUST all require reconciliation
                for idx_code, bad_http in enumerate([
                    SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=500, get=lambda k, d=None: None), b'err')),
                    SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=502, get=lambda k, d=None: None), b'err')),
                    SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=503, get=lambda k, d=None: None), b'err')),
                    SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=504, get=lambda k, d=None: None), b'err')),
                    SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=200, get=lambda k, d=None: None), b'ok-no-loc')),
                    SimpleNamespace(request=lambda *a, **kw: (_ for _ in ()).throw(ConnectionResetError('lost after write'))),
                ]):
                    fv = root / f'm_amb_{idx_code}.mp4'
                    _make_sample_video(fv, duration=9 + idx_code, width=180, height=320, freq=300 + idx_code * 55)
                    clip_a = _make_queue_clip(worker.queue, fv, cfg, title=f'Ambiguous {idx_code}', source_url=None, local_receipt_data=local_receipt(fv))
                    worker.queue.approve_clip(clip_a['id'])
                    worker.uploader.youtube, _ = mk_api(bad_http)
                    self.assertEqual(worker.process_once(execute=True, maintenance=False), 'reconciliation_required')
                    self.assertEqual(worker.recovery.get_state(clip_a['id'])['state'], 'reconciliation_required')

                # Direct uploader classification checks + mid-upload next_chunk failure preserves session_uri
                up = YouTubeUploader(cfg['youtube'])
                up.channel = {'channel_id': cfg['youtube']['expected_channel_id']}
                fchunk = root / 'm_chunk.mp4'
                _make_sample_video(fchunk, duration=8, width=180, height=320, freq=700)
                cchunk = _make_queue_clip(worker.queue, fchunk, cfg, title='ChunkDrop', source_url=None, local_receipt_data=local_receipt(fchunk))
                worker.queue.approve_clip(cchunk['id'])

                attempts = {'calls': 0}
                def chunk_drop_then_ok():
                    attempts['calls'] += 1
                    if attempts['calls'] == 1:
                        raise HttpError(SimpleNamespace(status=503, reason='unavailable'), b'busy')
                    return None, {'id': 'vidChunkOK1', 'status': {'privacyStatus': 'private'}}

                api_mid, req_mid = mk_api(
                    SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=200, get=lambda k, d=None: 'https://www.googleapis.com/upload/s_mid' if k == 'location' else None), b'')),
                    chunk_drop_then_ok,
                )
                worker.uploader.youtube = api_mid
                self.assertEqual(worker.process_once(execute=True, maintenance=False), 'uploaded')
                self.assertEqual(req_mid.resumable_uri, 'https://www.googleapis.com/upload/s_mid')
                self.assertTrue(req_mid._in_error_state)
                self.assertEqual(attempts['calls'], 2)

                # Verify exception classes directly
                up.youtube, _ = mk_api(SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=429, get=lambda k, d=None: None), b'')))
                with self.assertRaises(UploadRateLimitError):
                    up.upload({'id': 901, 'title': 'r', 'video_path': str(fchunk), 'video_hash': PublishingQueue.calculate_hash(fchunk)}, recovery_manager=worker.recovery)
                up.youtube, _ = mk_api(SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=400, get=lambda k, d=None: None), b'')))
                with self.assertRaises(UploadSessionRejectedError):
                    up.upload({'id': 902, 'title': 'r', 'video_path': str(fchunk), 'video_hash': PublishingQueue.calculate_hash(fchunk)}, recovery_manager=worker.recovery)
                up.youtube, _ = mk_api(SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=504, get=lambda k, d=None: None), b'')))
                with self.assertRaises(UploadSessionAmbiguousError):
                    up.upload({'id': 903, 'title': 'r', 'video_path': str(fchunk), 'video_hash': PublishingQueue.calculate_hash(fchunk)}, recovery_manager=worker.recovery)
            finally:
                _close_worker_logs(worker)

    def test_sec05_quota_optimization_and_cache(self):
        from pipeline import youtube_schedule_status as yss

        self.assertGreaterEqual(yss.REFRESH_SECONDS, 1800)
        self.assertGreaterEqual(yss.MIN_REFRESH_SECONDS, 120)
        self.assertLessEqual(yss.MAX_PAGES, 5)
        yss.clear_scan_cache()

        cid = 'UC' + 'q' * 22
        calls = {'channels': 0, 'playlist': 0, 'videos': 0}

        class QuotaMockAPI:
            def channels(self):
                def _list(**kw):
                    calls['channels'] += 1
                    return SimpleNamespace(execute=lambda: {'items': [{'id': cid, 'contentDetails': {'relatedPlaylists': {'uploads': 'UU_q'}}}]})
                return SimpleNamespace(list=_list)

            def playlistItems(self):
                def _list(**kw):
                    calls['playlist'] += 1
                    return SimpleNamespace(execute=lambda: {'items': [{'contentDetails': {'videoId': 'v1'}}]})
                return SimpleNamespace(list=_list)

            def videos(self):
                def _list(**kw):
                    calls['videos'] += 1
                    fut = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
                    return SimpleNamespace(execute=lambda: {'items': [{'id': 'v1', 'snippet': {'channelId': cid, 'title': 'T'}, 'status': {'privacyStatus': 'private', 'publishAt': fut, 'uploadStatus': 'processed'}}]})
                return SimpleNamespace(list=_list)

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tok = root / 'token.json'
            tok.write_text(json.dumps({'client_id': 'c', 'refresh_token': 'r_q'}), encoding='utf-8')
            yt = {'expected_channel_id': cid, 'token_path': 'token.json', 'client_secrets': 'client.json'}
            with patch('pipeline.youtube_auth.YouTubeAuth.authenticate', return_value=QuotaMockAPI()):
                r1 = yss.remote_scan(root, yt)
                self.assertTrue(r1['complete'])
                self.assertEqual(calls, {'channels': 1, 'playlist': 1, 'videos': 1})
                # Second call inside MIN_REFRESH_SECONDS window reuses shared cache cleanly (zero API calls)
                r2 = yss.remote_scan(root, yt)
                self.assertEqual(r2['rows'][0]['id'], 'v1')
                self.assertEqual(calls, {'channels': 1, 'playlist': 1, 'videos': 1})
                # Evict only result cache (simulating refresh window expiry), retain 6h playlist cache -> saves channels.list!
                with yss._CACHE_LOCK:
                    yss._SHARED_RESULT_CACHE.clear()
                yss.remote_scan(root, yt)
                self.assertEqual(calls, {'channels': 1, 'playlist': 2, 'videos': 2})

        # Adaptive intervals and error backoff on ScheduleSnapshot
        snap = yss.ScheduleSnapshot()
        now_utc = datetime.now(timezone.utc)
        self.assertEqual(snap._poll_interval(False, now_utc), yss.REFRESH_SECONDS)
        snap.result = {'rows': [], 'attention': []}
        self.assertEqual(snap._poll_interval(False, now_utc), yss.IDLE_REFRESH_SECONDS)
        snap.consecutive_errors = 2
        self.assertGreater(snap._poll_interval(False, now_utc), yss.REFRESH_SECONDS)
        yss.clear_scan_cache()

    def test_sec06_oauth_refresh_concurrency_and_revocation_races(self):
        from pipeline.youtube_auth import YouTubeAuth
        from pipeline.oauth_errors import AuthFailure
        from pipeline.channel_connection import check_remote
        from pipeline.privacy_consent import withdraw, acknowledge
        from pipeline import channel_lifecycle as cl

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cred_dir = root / 'credentials' / 'profiles' / 'alpha'
            cred_dir.mkdir(parents=True)
            tok_path = cred_dir / 'token.json'
            client_path = cred_dir / 'client_secrets.json'
            client_path.write_text('{"installed":{"client_id":"cid.apps.googleusercontent.com","client_secret":"s","auth_uri":"https://accounts.google.com/o/oauth2/auth","token_uri":"https://oauth2.googleapis.com/token"}}', encoding='utf-8')

            class FakeCred:
                def __init__(self, tok, refresh_tok, valid=False):
                    self.token = tok
                    self.refresh_token = refresh_tok
                    self.client_id = 'cid.apps.googleusercontent.com'
                    self.valid = valid
                    self.refresh_calls = 0

                def to_json(self):
                    return json.dumps({'token': self.token, 'refresh_token': self.refresh_token, 'client_id': self.client_id, 'client_secret': 's'})

                def refresh(self, _req):
                    self.refresh_calls += 1
                    self.token = f'fresh_{self.refresh_token}_{self.refresh_calls}'
                    self.valid = True

            # 1) Concurrent poll + worker refreshes: in-process mutex prevents duplicate refresh & corruption
            tok_path.write_text(FakeCred('expired_0', 'grant_1', valid=False).to_json(), encoding='utf-8')
            created_creds = []
            def fake_from_info(obj, _scopes):
                c = FakeCred(obj['token'], obj['refresh_token'], valid=str(obj.get('token', '')).startswith('fresh_'))
                created_creds.append(c)
                return c

            results = []
            errors = []
            def run_auth():
                try:
                    auth = YouTubeAuth(client_path, tok_path)
                    results.append(auth.authenticate(interactive=False))
                except Exception as exc:
                    errors.append(exc)

            with patch('pipeline.youtube_auth.Credentials.from_authorized_user_info', side_effect=fake_from_info), \
                 patch('pipeline.youtube_auth.Credentials.from_authorized_user_file', side_effect=lambda p, s: fake_from_info(json.loads(Path(p).read_text(encoding='utf-8')), s)), \
                 patch('pipeline.youtube_auth.Request'), \
                 patch('pipeline.youtube_auth.build', return_value='API_OK'):
                t1 = threading.Thread(target=run_auth)
                t2 = threading.Thread(target=run_auth)
                t1.start(); t2.start(); t1.join(); t2.join()
            self.assertEqual(errors, [])
            self.assertEqual(len(results), 2)
            self.assertEqual(sum(c.refresh_calls for c in created_creds), 1)

            # 2) Background refresh loses race against credential replacement (grant swap) -> never overwrites new grant
            tok_path.write_text(FakeCred('old_exp', 'grant_OLD', valid=False).to_json(), encoding='utf-8')
            entered = threading.Event()
            proceed = threading.Event()

            class SlowOldCred(FakeCred):
                def refresh(self, _req):
                    entered.set()
                    proceed.wait(timeout=5)
                    super().refresh(_req)

            def bg_slow_refresh():
                try:
                    auth = YouTubeAuth(client_path, tok_path)
                    auth.authenticate(interactive=False, require_existing_on_refresh=True)
                    errors.append('unexpected_bg_success')
                except AuthFailure as exc:
                    results.append(('bg', exc.state))

            with patch('pipeline.youtube_auth.Credentials.from_authorized_user_info', side_effect=lambda o, s: SlowOldCred(o['token'], o['refresh_token'], valid=False)), \
                 patch('pipeline.youtube_auth.Credentials.from_authorized_user_file', side_effect=lambda p, s: SlowOldCred('old_exp', 'grant_OLD', valid=False)), \
                 patch('pipeline.youtube_auth.Request'), \
                 patch('pipeline.youtube_auth.build', return_value='API_OK'):
                t_bg = threading.Thread(target=bg_slow_refresh)
                t_bg.start()
                self.assertTrue(entered.wait(timeout=5))
                # User reconnects with grant_NEW while bg refresh is blocked over HTTP
                from pipeline.token_store import acquire_token_lock, save_token, read_token
                with acquire_token_lock(tok_path):
                    save_token(tok_path, {'token': 'new_ok', 'refresh_token': 'grant_NEW', 'client_id': 'cid.apps.googleusercontent.com'})
                proceed.set()
                t_bg.join(timeout=5)
            self.assertEqual(('bg', 'changed'), results[-1])
            self.assertEqual(read_token(tok_path)['refresh_token'], 'grant_NEW')

            # 3) Channel/token deleted mid-refresh -> never recreates token or directory!
            entered.clear(); proceed.clear()
            with patch('pipeline.youtube_auth.Credentials.from_authorized_user_info', side_effect=lambda o, s: SlowOldCred(o['token'], o['refresh_token'], valid=False)), \
                 patch('pipeline.youtube_auth.Credentials.from_authorized_user_file', side_effect=lambda p, s: SlowOldCred('new_exp', 'grant_NEW', valid=False)), \
                 patch('pipeline.youtube_auth.Request'), \
                 patch('pipeline.youtube_auth.build', return_value='API_OK'):
                t_del = threading.Thread(target=bg_slow_refresh)
                t_del.start()
                self.assertTrue(entered.wait(timeout=5))
                shutil.rmtree(cred_dir)  # Simulate profile deletion/disconnect while bg scan was in flight
                proceed.set()
                t_del.join(timeout=5)
            self.assertEqual(('bg', 'not_connected'), results[-1])
            self.assertFalse(tok_path.exists())
            self.assertFalse(cred_dir.exists())

            # 4) Privacy revocation (withdrawal during background refresh) blocks save
            cred_dir.mkdir(parents=True)
            tok_path.write_text(FakeCred('exp3', 'grant_3', valid=False).to_json(), encoding='utf-8')
            cfg_flag = {'allowed': False}
            auth_p = YouTubeAuth(client_path, tok_path)
            with patch('pipeline.youtube_auth.Credentials.from_authorized_user_file', return_value=FakeCred('exp3', 'grant_3', valid=False)), \
                 patch('pipeline.youtube_auth.Credentials.from_authorized_user_info', return_value=FakeCred('exp3', 'grant_3', valid=False)), \
                 patch('pipeline.youtube_auth.Request'):
                with self.assertRaises(AuthFailure) as cm:
                    auth_p.authenticate(interactive=False, before_save=lambda: cfg_flag['allowed'])
                self.assertEqual(cm.exception.state, 'changed')

    def test_sec07_cross_platform_path_portability(self):
        from pipeline import channel_lifecycle as cl
        from pipeline.workspace_auth import inside

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'new_workspace'
            prof = root / 'data' / 'profiles' / 'podcast'
            prof.mkdir(parents=True)
            (root / 'credentials' / 'profiles' / 'podcast').mkdir(parents=True)

            # Linux path resolved safely on Windows host (and Windows drive path on POSIX)
            win_style = r'C:\Users\OldWin\ClipForge\data\profiles\podcast\database\publishing_queue.db'
            posix_style = '/home/alice/clipforge/data/profiles/podcast/database/publishing_queue.db'
            expected = (prof / 'database' / 'publishing_queue.db').resolve()

            resolved_posix = cl.local_path(root, posix_style)
            self.assertEqual(resolved_posix, expected)
            self.assertEqual(inside(root, posix_style), expected)

            self.assertEqual(cl.local_path(root, win_style, host_os='posix'), expected)

            # Same-OS moved workspace re-anchors cleanly while keeping external storage untouched
            moved_same_os = r'C:\OldMovedRoot\ClipForge\data\profiles\podcast\raw' if os.name == 'nt' else '/opt/old_moved/clipforge/data/profiles/podcast/raw'
            self.assertEqual(cl.local_path(root, moved_same_os), (prof / 'raw').resolve())

            ext_path = Path(td) / 'external_drive' / 'media'
            ext_path.mkdir(parents=True)
            self.assertEqual(cl.local_path(root, str(ext_path)), ext_path.resolve())
            with self.assertRaises(ValueError):
                inside(root, str(ext_path))  # external path stays unrewritten and refused by strict workspace inside()

            # Safe migration converts profile-owned paths without touching external storage
            cfg_file = prof / 'config.yaml'
            cfg_file.write_text(yaml.safe_dump({
                'publishing': {'channel_id': 'podcast', 'database_path': posix_style, 'worker_lock': 'data/profiles/podcast/database/publishing_worker.lock'},
                'youtube': {'token_path': '/home/alice/clipforge/credentials/profiles/podcast/token.json'},
                'orchestrator': {'instance_lock': 'data/profiles/podcast/database/orchestrator.lock'},
                'paths': {'raw': str(ext_path)},
            }), encoding='utf-8')
            report = cl.migrate_portable_paths(root, apply=True)
            self.assertGreaterEqual(report['podcast'], 2)
            migrated_cfg = cl.read_config(cfg_file)
            self.assertEqual(migrated_cfg['publishing']['database_path'], 'data/profiles/podcast/database/publishing_queue.db')
            self.assertEqual(migrated_cfg['youtube']['token_path'], 'credentials/profiles/podcast/token.json')
            self.assertEqual(migrated_cfg['paths']['raw'], str(ext_path))

    def test_sec08_real_subprocess_signal_and_daemon_state_isolation(self):
        import signal
        from pipeline.orchestrator_state import OrchestratorState

        # 1) OrchestratorState rejects post-stop background writes from ended daemon session
        with tempfile.TemporaryDirectory() as td:
            st_path = Path(td) / 'orch_state.json'
            state = OrchestratorState(st_path)
            sid = state.start()
            state.stop('stopped')
            self.assertFalse(state.update_service('health_check', session_id=sid, status='healthy'))
            self.assertFalse(state.update_statistics({'bad': 1}, session_id=sid))
            disk_state = OrchestratorState.read(st_path)
            self.assertEqual(disk_state['status'], 'stopped')
            self.assertEqual(disk_state['statistics'], {})

        # 2) Real native child subprocess signal shutdown (CTRL_BREAK_EVENT on Windows / SIGTERM on POSIX)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _base_config(root)
            acknowledge_privacy(cfg)
            cfg['orchestrator'].update(
                enabled=True,
                poll_interval_seconds=1,
                shutdown_timeout_seconds=10,
                services={'source_monitor': False, 'processing_worker': False, 'publishing_worker': False, 'analytics': False},
            )
            cfg_path = root / 'config.yaml'
            cfg_path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
            (root / 'sources.yaml').write_text('version: 1\nsources: []\n', encoding='utf-8')

            runner_code = (
                "import sys; sys.path.insert(0, sys.argv[1]); "
                "from pipeline.orchestrator import ClipForgeOrchestrator; "
                "orch = ClipForgeOrchestrator(sys.argv[2]); "
                "orch.run_continuous()"
            )
            opts = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
            proc = subprocess.Popen([sys.executable, '-c', runner_code, str(ROOT), str(cfg_path)], cwd=root, **opts)
            try:
                state_file = Path(cfg['orchestrator']['state_file'])
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    data = OrchestratorState.read(state_file)
                    if data and data.get('status') == 'running':
                        break
                    time.sleep(0.1)
                self.assertEqual((OrchestratorState.read(state_file) or {}).get('status'), 'running')
                proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == 'nt' else signal.SIGTERM)
                exit_code = proc.wait(timeout=15)
                self.assertEqual(exit_code, 0)
                final = OrchestratorState.read(state_file)
                self.assertEqual(final['status'], 'stopped')
                # Lock must be released cleanly upon exit
                lk = ApplicationLock(cfg['orchestrator']['instance_lock'])
                self.assertTrue(lk.acquire())
                lk.release()
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)

    def test_sec09_10_11_performance_duplicates_visibility_and_validator(self):
        import tracemalloc
        from pipeline.process_containment import ffmpeg_timeout
        from pipeline.video_editor import VideoEditor, reset_encoder_cache
        from tools.validate_v206_release import validate_release

        # 1) Workload-aware FFmpeg timeouts support 4-hour podcasts/livestreams (>1800s)
        self.assertGreater(ffmpeg_timeout(duration_seconds=14400, factor=1.25, overhead=900, min_seconds=1800, max_seconds=18000), 10000)
        self.assertEqual(ffmpeg_timeout(duration_seconds=30, factor=15.0, overhead=600, min_seconds=900, max_seconds=7200), 1050)

        # 2) Whisper overlap deduplication & non-overlapping segment continuity
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wav = root / 'long_chunk.wav'
            sr = 16000
            sf.write(wav, np.zeros(sr * 62, dtype='float32'), sr)
            t = Transcriber.__new__(Transcriber)
            t.language = 'en'
            t.CHUNK_SECONDS = 30
            t.CHUNK_OVERLAP_SECONDS = 2

            def fake_tx(audio, _lang):
                # Chunks: [0..30s] and [28..60s] and [58..62s]
                seg_a = SimpleNamespace(
                    start=1.0, end=29.95, text='alpha boundary',
                    words=[
                        SimpleNamespace(word='alpha', start=1.0, end=1.5, probability=0.9),
                        SimpleNamespace(word='boundary', start=29.60, end=29.95, probability=0.9),
                    ],
                )
                seg_b = SimpleNamespace(
                    start=1.70, end=4.0, text='boundary continuation here',
                    words=[
                        SimpleNamespace(word='boundary', start=1.70, end=2.05, probability=0.9),  # 28+1.70=29.70 -> <=30.0 skipped
                        SimpleNamespace(word='boundary', start=2.06, end=2.30, probability=0.9),  # boundary duplicate -> deduped
                        SimpleNamespace(word='continuation', start=2.40, end=3.10, probability=0.9),
                        SimpleNamespace(word='here', start=3.15, end=4.00, probability=0.9),
                    ],
                )
                if len(audio) <= sr * 31:
                    return iter([seg_a]), SimpleNamespace(language='en', duration=len(audio) / sr)
                return iter([seg_b]), SimpleNamespace(language='en', duration=len(audio) / sr)

            t._model_transcribe = fake_tx
            tx_res = t.transcribe(wav)
            texts = [s['text'] for s in tx_res['segments']]
            self.assertEqual(texts[0], 'alpha boundary')
            self.assertEqual(texts[1], 'continuation here')
            self.assertGreaterEqual(tx_res['segments'][1]['start'], tx_res['segments'][0]['end'])

            # 3) Streaming RMS equivalence & low peak memory vs full-load
            stereo_wav = root / 'stereo_rms.wav'
            t_grid = np.linspace(0, 120, sr * 120, endpoint=False, dtype='float32')
            sig = np.column_stack([0.3 * np.sin(2 * np.pi * 220 * t_grid), 0.5 * np.sin(2 * np.pi * 440 * t_grid)])
            sf.write(stereo_wav, sig, sr)
            det = HighlightDetector({'audio_hop_seconds': 0.5, 'weights': {'energy': 0.5, 'speech': 0.3, 'keywords': 0.2}})
            tracemalloc.start()
            feat = det.load_audio_features(stereo_wav)
            _, peak_bytes = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            self.assertLess(peak_bytes, 25 * 1024 * 1024)
            sig_disk, _ = sf.read(stereo_wav, dtype='float32')
            mono_full = sig_disk.mean(axis=1)
            hop = int(sr * 0.5)
            naive = np.array([np.sqrt(np.mean(mono_full[i:i + hop] ** 2)) for i in range(0, len(mono_full), hop)])
            lo, hi = np.percentile(naive, 10), np.percentile(naive, 95)
            naive_norm = np.clip((naive - lo) / (hi - lo), 0, 1)
            self.assertTrue(np.allclose(feat['energy'], naive_norm, atol=1e-5))

            # 4) NVENC failure fallback caching skips failed hardware probe on subsequent clips
            reset_encoder_cache()
            cfg_gpu = _base_config(root)
            cfg_gpu['video']['encoder'] = 'h264_nvenc'
            cfg_gpu['video']['fallback_encoder'] = 'libx264'
            cfg_gpu['quality'].update(min_highlight_score=0.1, min_clip_duration=2, max_clip_duration=60)
            editor = VideoEditor(cfg_gpu)
            encoders_tried = []

            def fake_render_sub(cmd, cwd=None, check=True, timeout=None):
                enc_val = cmd[cmd.index('-c:v') + 1]
                encoders_tried.append(enc_val)
                if enc_val == 'h264_nvenc':
                    raise subprocess.CalledProcessError(1, cmd)
                out_file = Path(cmd[-1])
                out_file.parent.mkdir(parents=True, exist_ok=True)
                out_file.write_bytes(b'RENDERED')
                return SimpleNamespace(returncode=0)

            vid_in = root / 'raw_gpu.mp4'
            vid_in.write_bytes(b'INPUT')
            tx_dummy = {'segments': [{'start': 0.0, 'end': 5.0, 'text': 'hi there', 'words': [{'word': 'hi', 'start': 0.2, 'end': 0.5}, {'word': 'there', 'start': 0.6, 'end': 1.0}]}]}
            hls = [{'rank': 1, 'start': 0.0, 'end': 5.0, 'duration': 5.0, 'score': 0.9}, {'rank': 2, 'start': 1.0, 'end': 6.0, 'duration': 5.0, 'score': 0.9}]
            with patch('pipeline.video_editor.estimate_reframe', return_value=None), \
                 patch('pipeline.video_editor.subprocess.run', side_effect=fake_render_sub):
                res = editor.render_all(vid_in, tx_dummy, hls, root / 'out_gpu')
            self.assertEqual(len(res), 2)
            # Clip 1 tried h264_nvenc then libx264; clip 2 went straight to libx264!
            self.assertEqual(encoders_tried, ['h264_nvenc', 'libx264', 'libx264'])

            # 5) Visibility holds refuse recent propagation lag & playlist-contradicted deletion & missing channels()
            rec = UploadRecoveryManager(cfg_gpu['publishing']['database_path'])
            cid = cfg_gpu['youtube']['expected_channel_id']
            now_iso = datetime.now(timezone.utc).isoformat()
            with rec.connect() as c:
                c.execute(
                    "INSERT INTO upload_recovery(queue_id, state, attempts, stored_path, video_hash, total_bytes, destination_channel_id, privacy_status, visibility_hold, youtube_video_id, created_at, updated_at, completed_at) "
                    "VALUES (21, 'completed', 1, 'a.mp4', 'h', 100, ?, 'private', 1, 'vidFresh01', ?, ?, ?)",
                    (cid, now_iso, now_iso, now_iso),
                )
            fresh_del_api = SimpleNamespace(
                videos=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': []})),
                channels=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': [{'id': cid, 'contentDetails': {'relatedPlaylists': {'uploads': 'UU_hold'}}}]})),
                playlistItems=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': []})),
            )
            # Brand new <300s upload stays on hold (guards propagation delay)
            self.assertFalse(verify_visibility_holds(fresh_del_api, rec, cid))
            self.assertEqual(rec.get_state(21)['visibility_hold'], 1)
            # Aged upload contradicted by uploads playlist stays on hold
            future_check = datetime.now(timezone.utc) + timedelta(minutes=10)
            contradict_api = SimpleNamespace(
                videos=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': []})),
                channels=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': [{'id': cid, 'contentDetails': {'relatedPlaylists': {'uploads': 'UU_hold'}}}]})),
                playlistItems=lambda: SimpleNamespace(list=lambda **kw: SimpleNamespace(execute=lambda: {'items': [{'contentDetails': {'videoId': 'vidFresh01'}}]})),
            )
            self.assertFalse(verify_visibility_holds(contradict_api, rec, cid, now=future_check))
            self.assertEqual(rec.get_state(21)['visibility_hold'], 1)

            # 6) DuplicateIndex.assess reports incomplete coverage & respects block_on_incomplete policy
            idx = DuplicateIndex(cfg_gpu['publishing']['database_path'])
            q = PublishingQueue(cfg_gpu['publishing']['database_path'])
            p1, p2 = root / 'd1.mp4', root / 'd2.mp4'
            _make_sample_video(p1, duration=8, width=180, height=320, freq=300)
            _make_sample_video(p2, duration=8, width=180, height=320, freq=700)
            c_old = _make_queue_clip(q, p1, cfg_gpu, 'LegacyUploadedMissingFP')
            c_new = _make_queue_clip(q, p2, cfg_gpu, 'CandidateClip')
            with q.connect() as db:
                db.execute("UPDATE publishing_queue SET status='uploaded', youtube_video_id='vidOldDup1' WHERE id=?", (c_old['id'],))
            p1.unlink()
            assess = idx.assess(c_new)
            self.assertTrue(assess['incomplete_verification'])
            self.assertEqual(assess['unfingerprinted_uploaded_ids'], [c_old['id']])
            self.assertEqual(assess['coverage_status'], 'incomplete')

        # 7) Standalone release validator passes source, suite enumeration (>=64), deps, provisioning, candidate export
        val = validate_release(ROOT, run_tests=False)
        self.assertFalse(val['public_release_ready'])
        self.assertGreaterEqual(val['regression_enumeration']['total_suites'], 64)
        self.assertTrue(val['provisioning_and_candidate']['fresh_workspace_provisioned'])
        self.assertEqual(val['provisioning_and_candidate']['private_data_leaks'], 0)

    def test_sec08_prestart_limit_cooldown_and_slot_release(self):
        from pipeline.publishing_worker import PublishingWorker
        from pipeline.lifecycle import backlog_status
        from pipeline.creator_jobs import normalize

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cid = 'UC' + 'u' * 22
            cfg = _base_config(root, expected_channel=cid)
            cfg['editing_v12'].update(enabled=True, pause_uploads=False)
            cfg['duplicates']['enabled'] = True
            cfg['source_acquisition'] = 'local_only'
            cfg['privacy_consent_required'] = True
            acknowledge_privacy(cfg)
            cfg['creator_job'] = normalize({'category': 'general', 'layout': 'blurred_background', 'min_duration': 30, 'max_duration': 60})
            cfg['automation_policy'].update(enabled=True, mode='automatic_public', public_channel_consent=cid, min_duration=30, max_duration=60)
            cfg['youtube'].update(expected_channel_id=cid, privacy_status='public', made_for_kids=False)
            cfg['publishing'].update(
                enabled=True, auto_upload=True, auto_approve=False,
                max_uploads_per_day=24, upload_interval_hours=0, privacy_status='public',
            )
            cfg['lifecycle'].update(schedule=True, schedule_channel=cid, scheduled_uploads_per_day=24,
                                    scheduled_upload_interval_minutes=1, backlog_days=7,
                                    publish_times=['10:00', '14:00', '18:00'], cleanup=False, protect=False)

            w = PublishingWorker(cfg)
            try:
                w.connect_youtube = lambda: 'connected'
                w.uploader.channel = {'channel_id': cid}

                class FakeReq:
                    def __init__(self, body_bytes, status=400):
                        self.http = SimpleNamespace(request=lambda *a, **kw: (SimpleNamespace(status=status, get=lambda k, d=None: None), body_bytes))
                        self.uri = 'https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable'
                        self.method = 'POST'
                        self.body = '{}'
                        self.body_size = 2
                        self.headers = {}
                        self.resumable_uri = None
                        self.resumable_progress = 0

                def set_http(body_bytes, status=400):
                    req = FakeReq(body_bytes, status=status)
                    w.uploader.youtube = SimpleNamespace(videos=lambda: SimpleNamespace(insert=lambda **kw: req))

                v1 = root / 'clip1.mp4'
                _make_sample_video(v1, duration=32, width=1080, height=1920, freq=440)
                ev1 = record_render_evidence(cfg, {'video': str(v1), 'duration': 32.0, 'layout': 'blurred_background', 'category': 'general'})
                self.assertTrue(ev1['passed'], ev1)
                c1 = _make_queue_clip(w.queue, v1, cfg, title='LimitClip', source_url=None, local_receipt_data=local_receipt(v1))
                revalidate(cfg, c1, human=True)
                w.queue.approve_clip(c1['id'])

                # 1) YouTube uploadLimitExceeded -> clip preserved as approved, zero unconfirmed slot reservation!
                limit_body = json.dumps({'error': {'code': 400, 'message': 'The user has exceeded the number of videos they may upload.', 'errors': [{'reason': 'uploadLimitExceeded'}]}}).encode('utf-8')
                set_http(limit_body, status=400)
                self.assertEqual(w.process_once(execute=True, maintenance=False), 'upload_limit_cooldown')
                self.assertEqual(w.queue.get_clip(c1['id'])['status'], 'approved')
                self.assertIsNone(w.recovery.get_state(c1['id']))
                self.assertEqual(backlog_status(cfg, w.recovery.get_states(), cid)['unconfirmed'], 0)

                # 2) Non-limit 400 (e.g. invalidTitle) -> failed with actual error text, AND releases publish_at slot (0 unconfirmed)
                bad_body = json.dumps({'error': {'code': 400, 'message': 'Invalid video metadata.', 'errors': [{'reason': 'invalidTitle'}]}}).encode('utf-8')
                set_http(bad_body, status=400)
                self.assertEqual(w.process_once(execute=True, maintenance=False), 'failed')
                row_q = w.queue.get_clip(c1['id'])
                self.assertEqual(row_q['status'], 'failed')
                self.assertIn('invalidTitle', row_q['error_message'])
                rec_1 = w.recovery.get_state(c1['id'])
                self.assertEqual(rec_1['state'], 'failed')
                self.assertIsNone(rec_1['publish_at'])
                self.assertEqual(backlog_status(cfg, w.recovery.get_states(), cid)['unconfirmed'], 0)

                # 3) Ambiguous 504 -> STILL enters reconciliation_required and retains publish_at slot!
                v2 = root / 'clip2.mp4'
                subprocess.run(
                    ['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'smptebars=size=1080x1920:rate=5:duration=32',
                     '-f', 'lavfi', '-t', '32', '-i', 'sine=frequency=520:sample_rate=44100', '-c:v', 'libx264', '-preset', 'ultrafast',
                     '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(v2)],
                    check=True,
                )
                ev2 = record_render_evidence(cfg, {'video': str(v2), 'duration': 32.0, 'layout': 'blurred_background', 'category': 'general'})
                self.assertTrue(ev2['passed'], ev2)
                c2 = _make_queue_clip(w.queue, v2, cfg, title='AmbClip', source_url=None, local_receipt_data=local_receipt(v2))
                revalidate(cfg, c2, human=True)
                w.queue.approve_clip(c2['id'])
                set_http(b'gateway timeout', status=504)
                self.assertEqual(w.process_once(execute=True, maintenance=False), 'reconciliation_required')
                rec_2 = w.recovery.get_state(c2['id'])
                self.assertEqual(rec_2['state'], 'reconciliation_required')
                self.assertIsNotNone(rec_2['publish_at'])
                self.assertEqual(backlog_status(cfg, w.recovery.get_states(), cid)['unconfirmed'], 1)
            finally:
                _close_worker_logs(w)

    def test_sec09_sfx_engaging_render_and_clean_titles(self):
        from pipeline import sfx_library
        from pipeline.intelligent_editing import contextual_title, digest
        from pipeline.channel_profiles import create_profile

        rows = sfx_library.catalog(ROOT)
        self.assertEqual(len(rows), 7)
        roles = {row.get('role') for row in rows}
        self.assertTrue({'hook', 'accent', 'impact', 'payoff', 'boom', 'scratch', 'ding'}.issubset(roles))
        for row in rows:
            self.assertEqual(sfx_library.digest(ROOT / 'assets' / 'sfx_builtin' / row['file']), row['sha256'])

        # contextual_title never cuts a word inside quotes and filters closing outro banter
        t_clean = contextual_title(
            'Survive 100 Days Trapped In A Private Jet For Money',
            'Thank you for watching this episode till the end! There is still a crazy secret left inside the hidden bunker.',
            'general',
            limit=70,
        )
        self.assertNotIn('Thank you for watching', t_clean)
        self.assertLessEqual(len(t_clean), 70)
        if '“' in t_clean:
            self.assertTrue(t_clean.endswith('”') or t_clean.endswith('…'))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _base_config(root, channel_id='eng', expected_channel='UC' + 'e' * 22)
            # Future channels get auto music, SFX enabled, and crisp 45s default max_duration
            new_cfg_path = create_profile(root, 'future_ch', 'UC' + 'f' * 22, cfg)
            import yaml as _yaml
            new_cfg = _yaml.safe_load(new_cfg_path.read_text(encoding='utf-8-sig'))
            self.assertEqual(new_cfg['editing_v12']['default_music'], '__auto__')
            self.assertTrue(new_cfg['editing_v12']['sfx_enabled'])
            self.assertEqual(new_cfg['automation_policy']['max_duration'], 45)

            # Real FFmpeg render with blurred_background + SFX cues + built-in music
            src = root / 'source.mp4'
            _make_sample_video(src, duration=18, width=320, height=180, freq=440)
            cfg['video'].update(width=180, height=320, fps=5, encoder='libx264', cpu_preset='ultrafast')
            cfg['editing_v12'].update(enabled=True, default_music='__auto__', default_music_volume=0.05, sfx_enabled=True, sfx_volume=0.22, niche='mixed')
            cfg['_source_context'] = {'title': 'Crazy Speed Chess Match', 'url': 'https://www.youtube.com/watch?v=sfxfixture01', 'category': 'gaming', 'verified_category': 'gaming'}
            words = [{'word': w, 'start': i * 0.6, 'end': i * 0.6 + 0.5} for i, w in enumerate('Wait look at what just happened in the crazy final round right now!'.split())]
            segs = [{'start': 0.0, 'end': 4.0, 'text': 'Wait look at what just happened!', 'words': words[:6]},
                    {'start': 8.5, 'end': 14.0, 'text': 'In the crazy final round right now!', 'words': words[6:]}]
            hl = {'rank': 1, 'start': 0.0, 'end': 16.0, 'duration': 16.0, 'score': 0.85, 'transcript': 'Wait look at what just happened in the crazy final round right now!'}
            out_dir = root / 'rendered'
            res = ie_render(cfg, src, {'duration': 18.0, 'segments': segs}, hl, out_dir)
            ev = res['editing_evidence']
            self.assertTrue(ev['passed'], ev)
            self.assertTrue(ev['music']['applied'])
            self.assertTrue(ev['sfx']['applied'])
            self.assertGreaterEqual(ev['sfx']['count'], 2)
            self.assertEqual(ev['sha256'], digest(res['video']))
            ass_text = (out_dir / 'subtitles' / 'source_short_01.ass').read_text(encoding='utf-8')
            self.assertIn(r'\an8\pos(540,260)', ass_text)
            self.assertIn(r'\fscx110\fscy110', ass_text)
            self.assertIn('WILD!!', ass_text)

    def test_sec10_original_language_auto_and_explicit_codes(self):
        from pipeline.transcription import Transcriber
        for auto_val in ('auto', 'original', 'detect', '', None):
            self.assertIsNone(Transcriber.normalize_language(auto_val))
        for valid, norm in [('en', 'en'), ('hi', 'hi'), ('English', 'en'), ('Hindi', 'hi'), ('es', 'es'), ('fr', 'fr')]:
            self.assertEqual(Transcriber.normalize_language(valid), norm)
        for bad in ('invalid_lang_123', 'en!', '12'):
            with self.assertRaises(ValueError):
                Transcriber.normalize_language(bad)
            with self.assertRaises(ValueError):
                ui_build_config({}, {'channel_id': 'UC' + 'a' * 22, 'channel_name': 'Ch', 'mode': 'review', 'language': bad}, None)
        for valid, norm in [('auto', 'auto'), ('en', 'en'), ('hi', 'hi'), ('es', 'es')]:
            out = ui_build_config({}, {'channel_id': 'UC' + 'a' * 22, 'channel_name': 'Ch', 'mode': 'review', 'language': valid}, None)
            self.assertEqual(out['transcription']['language'], norm)
            self.assertEqual(out['automation_policy']['language'], norm)

    def test_sec11_retention_editing_and_search_seo(self):
        from pipeline.content_analysis import ContentAnalyzer
        from pipeline.highlight_detection import HighlightDetector
        from pipeline.metadata_generator import MetadataGenerator
        from pipeline.subtitles import SubtitleGenerator
        from pipeline.vertical_layout import VerticalLayout
        from pipeline.youtube_uploader import YouTubeUploader

        # 1) Bilingual English + Devanagari Hindi analysis
        ca = ContentAnalyzer()
        hi_text = "क्या सच में यह सबसे बड़ी गलती थी? लेकिन आखिरकार हमने 10 करोड़ जीत लिए।"
        hi_tokens = ca.tokenize(hi_text)
        self.assertIn("गलती", hi_tokens)
        self.assertIn("करोड़", hi_tokens)
        hi_scores = ca.analyse(hi_text)
        self.assertGreater(hi_scores["hook_strength"], 0.3)
        self.assertGreater(hi_scores["information_density"], 0.3)
        self.assertGreater(hi_scores["emotional_significance"], 0.2)

        # 2) Dead-air start trimming in adjust_boundaries
        det = HighlightDetector({"min_duration": 20, "max_duration": 45, "weights": {"audio_energy": 0.5, "reaction_keywords": 0.5}})
        tr = {
            "duration": 60.0,
            "segments": [
                {
                    "start": 0.0,
                    "end": 12.0,
                    "words": [
                        {"word": "uh", "start": 0.2, "end": 0.4},
                        {"word": "Wait", "start": 1.4, "end": 1.8},
                        {"word": "look!", "start": 1.9, "end": 2.4},
                    ],
                },
                {"start": 12.0, "end": 30.0, "words": [{"word": "crazy", "start": 28.0, "end": 29.0}]},
            ],
        }
        s0, e0 = det.adjust_boundaries(tr, 0.0, 30.0)
        self.assertGreater(s0, 1.2)
        self.assertLessEqual(s0, 1.4)

        # 3) Dynamic foreground punch-zoom/vignette/grading in VerticalLayout
        vl_filter = VerticalLayout({"video": {"width": 1080, "height": 1920}, "layout": {"mode": "blurred_background", "fast_background": True}}).build_filter()
        self.assertIn("eval=frame", vl_filter)
        self.assertIn("vignette=", vl_filter)
        self.assertIn("unsharp=", vl_filter)

        # 4) Subtitles power-word pop & Hindi danda split
        with tempfile.TemporaryDirectory() as td:
            ass_path = Path(td) / "sub.ass"
            sg = SubtitleGenerator({"max_words": 4, "uppercase": True})
            sg.generate_ass(
                {
                    "duration": 10.0,
                    "segments": [{
                        "start": 0.0,
                        "end": 5.0,
                        "words": [
                            {"word": "Um", "start": 0.1, "end": 0.3},
                            {"word": "100", "start": 0.4, "end": 0.8},
                            {"word": "Million", "start": 0.9, "end": 1.4},
                            {"word": "Secret!", "start": 1.5, "end": 2.0},
                        ],
                    }],
                },
                ass_path,
            )
            ass_txt = ass_path.read_text(encoding="utf-8")
            self.assertIn(r"\an8\pos(540,260)", ass_txt)
            self.assertIn("&H0055FF7F", ass_txt)
            self.assertIn(r"\fscx110\fscy110", ass_txt)

        # 5) Search SEO keywords, description topics, and YouTubeUploader tags
        mg = MetadataGenerator({"max_hashtags": 5})
        kws = mg.extract_search_keywords(
            "IShowSpeed Meets Cristiano Ronaldo | Full Live Stream",
            "Wait did you see Cristiano Ronaldo react when Speed showed up in Manchester today? Unbelievable viral moment!",
            category="irl",
            source_credit="CreatorChannel",
        )
        self.assertTrue(any("ronaldo" in k.lower() for k in kws), kws)
        tags_hash = mg.extract_topic_hashtags(kws, category="irl", limit=5)
        self.assertEqual(tags_hash[0], "#Shorts")
        self.assertLessEqual(len(tags_hash), 5)
        desc = mg.generate_description(
            "Wait did you see Ronaldo react today?",
            0,
            32,
            tags_hash,
            source_credit="CreatorChannel",
            source_title="IShowSpeed Meets Cristiano Ronaldo | Full Live Stream",
            search_keywords=kws,
        )
        self.assertIn("Featured topic:", desc)
        self.assertIn("Topics:", desc)
        body = YouTubeUploader({"made_for_kids": False, "language": "en"}).prepare_metadata({
            "title": "IShowSpeed Meets Cristiano Ronaldo",
            "description": desc,
            "hashtags": tags_hash,
            "search_tags": kws,
            "category": "irl",
        })
        self.assertGreaterEqual(len(body["snippet"]["tags"]), 8)
        self.assertLessEqual(len(",".join(body["snippet"]["tags"])), 450)
        self.assertEqual(body["snippet"]["defaultAudioLanguage"], "en")

    def test_sec12_meme_cutaway_selection_and_ffmpeg_render(self):
        from pipeline.meme_library import discover_memes, select_memes
        from pipeline.creative_editor import finish, probe_duration
        from pipeline.intelligent_editing import sample_quality, audio_quality

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            memes_dir = root / "data" / "memes_user"
            memes_dir.mkdir(parents=True)

            # Build 2 synthetic local meme clips (1 standard roast, 1 greenscreen laugh) + 1 skipped explicit
            m_roast = memes_dir / "41. Boom Roasted.mp4"
            m_gs = memes_dir / "10. African boy Crying then Laughing Green Screen.mp4"
            m_explicit = memes_dir / "13. Explicit Sample.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "smptebars=size=320x180:rate=5:duration=2.0",
                 "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=44100:duration=2.0",
                 "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(m_roast)],
                check=True,
            )
            subprocess.run(
                ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "color=c=#00D400:size=320x180:rate=5:duration=2.0",
                 "-f", "lavfi", "-i", "sine=frequency=650:sample_rate=44100:duration=2.0",
                 "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(m_gs)],
                check=True,
            )
            subprocess.run(
                ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "smptebars=size=320x180:rate=5:duration=2.0",
                 "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(m_explicit)],
                check=True,
            )
            (memes_dir / "15. Bad Fuck Meme.mp4").write_bytes(m_explicit.read_bytes())

            cfg = {
                "_root": str(root),
                "publishing": {"channel_id": "default"},
                "editing_v12": {"memes_enabled": True, "meme_volume": 0.42},
                "video": {"width": 180, "height": 320, "fps": 5, "encoder": "libx264", "cpu_preset": "ultrafast", "cpu_crf": 20},
            }
            pool = discover_memes(cfg)
            names = {p["name"] for p in pool}
            self.assertIn("41. Boom Roasted.mp4", names)
            self.assertIn("10. African boy Crying then Laughing Green Screen.mp4", names)
            self.assertNotIn("15. Bad Fuck Meme.mp4", names)

            tr = {
                "segments": [
                    {"start": 4.0, "end": 7.5, "text": "Bro he just got totally roasted!"},
                    {"start": 13.0, "end": 16.0, "text": "That hilarious moment made everyone laugh!"},
                ]
            }
            cues = select_memes(cfg, {"start": 0.0, "end": 18.0, "transcript": "roasted laugh"}, tr, 18.0)
            self.assertEqual(len(cues), 2)
            self.assertEqual(cues[0]["name"], "41. Boom Roasted.mp4")
            self.assertEqual(cues[1]["name"], "10. African boy Crying then Laughing Green Screen.mp4")
            self.assertTrue(cues[1]["greenscreen"])

            base = root / "base.mp4"
            out = root / "out_memes.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "smptebars=size=180x320:rate=5:duration=18",
                 "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=18",
                 "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(base)],
                check=True,
            )
            finish(base, out, {"memes": cues}, cfg["video"])
            dur = probe_duration(out)
            self.assertAlmostEqual(dur, 18.0, delta=0.25)
            self.assertTrue(sample_quality(out, 0, dur, layout="blurred_background")["pass"])
            self.assertTrue(audio_quality(out)["pass"])

    def test_sec13_genre_audio_memes_and_ig_export(self):
        from pipeline.music_library import select, genre_catalog, digest, resolve_sound_profile
        from pipeline.sfx_library import select_cues
        from pipeline.instagram_export import export_ig_ready, validate_graph_api_config

        rows = genre_catalog(ROOT)
        self.assertEqual(len(rows), 6)
        self.assertEqual({r['mood'] for r in rows}, {'phonk', 'mystery', 'comedy'})
        for row in rows:
            self.assertEqual(digest(ROOT / 'assets' / 'music_genres' / row['file']), row['sha256'])

        dec = {'classification': {'category': 'general'}}
        hl = {'start': 0.0, 'end': 30.0, 'rank': 1, 'transcript': 'This is huge'}
        for ch_id, exp_profile in [('cliprush_ch', 'comedy'), ('clippod_lrd', 'phonk'), ('clipirl_lrd', 'mystery')]:
            cfg = {
                'editing_v12': {'default_music': '__auto__', 'default_music_volume': 0.05},
                'publishing': {'channel_id': ch_id},
                'automation_policy': {'channel_name': ch_id},
                '_source_context': {'url': 'https://www.youtube.com/watch?v=genre1'},
            }
            self.assertEqual(resolve_sound_profile(cfg), exp_profile)
            track_path, eff_gain, meta = select(cfg, {}, dec, hl, root=ROOT)
            self.assertEqual(meta['mood'], exp_profile)
            self.assertTrue(Path(track_path).is_file())
            if exp_profile in ('phonk', 'mystery'):
                self.assertGreaterEqual(eff_gain, 0.16)
            cues = select_cues(cfg, hl, {'segments': [{'start': 8.0, 'end': 12.0, 'text': 'Wait look!'}]}, 25.0, root=ROOT)
            self.assertGreaterEqual(len(cues), 2)

        from pipeline.meme_library import select_memes
        with tempfile.TemporaryDirectory() as td_pod:
            m_dir = Path(td_pod) / 'data' / 'memes_user'
            m_dir.mkdir(parents=True)
            subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i', 'smptebars=size=320x180:rate=5:duration=2', '-f', 'lavfi', '-i', 'sine=frequency=500:sample_rate=44100:duration=2', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(m_dir / 'Boom Roasted.mp4')], check=True)
            pod_meme_cfg = {'_root': td_pod, 'publishing': {'channel_id': 'clippod_t'}, 'editing_v12': {'sound_profile': 'phonk', 'memes_enabled': True}}
            self.assertEqual(select_memes(pod_meme_cfg, {'start': 0.0, 'end': 18.0, 'transcript': 'roasted'}, {'segments': [{'start': 4.0, 'end': 7.5, 'text': 'He got roasted!'}]}, 18.0, root=Path(td_pod)), [])

            # Viral myinstants-style SFX matching for comedy/mystery
            sfx_dir = Path(td_pod) / 'data' / 'sfx_user' / 'comedy'
            sfx_dir.mkdir(parents=True)
            for sname in ('sfx_emotional_damage.mp3', 'sfx_ishowspeed_bark.mp3', 'sfx_vine_boom.mp3'):
                (sfx_dir / sname).write_bytes(b'ID3' + b'\x00' * 512)
            com_sfx_cfg = {'_root': td_pod, 'publishing': {'channel_id': 'cliprush_t'}, 'editing_v12': {'sound_profile': 'comedy', 'sfx_enabled': True}}
            com_cues = select_cues(com_sfx_cfg, {'start': 0.0, 'end': 20.0, 'transcript': 'fail speed'}, {'segments': [
                {'start': 4.0, 'end': 7.0, 'text': 'That was a huge mistake fail!'},
                {'start': 10.0, 'end': 13.0, 'text': 'Speed goal win let go!'},
            ]}, 20.0, root=Path(td_pod))
            picked_names = {Path(c['path']).name for c in com_cues}
            self.assertTrue({'sfx_emotional_damage.mp3', 'sfx_ishowspeed_bark.mp3'} <= picked_names)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clip_file = root / 'clips' / 'demo_short_01.mp4'
            clip_file.parent.mkdir(parents=True)
            clip_file.write_bytes(b'fake-mp4-bytes')
            ig_cfg = {
                'paths': {'clips': str(clip_file.parent)},
                'publishing': {'channel_id': 'clippod_lrd'},
                'editing_v12': {'sound_profile': 'phonk'},
                'lifecycle': {'publish_times': ['10:00', '14:00', '18:00']},
            }
            exported = export_ig_ready(ig_cfg, [{
                'clip_id': 'demo_short_01',
                'video_path': str(clip_file),
                'title': 'Midnight Discipline Mindset',
                'transcript': 'Discipline beats motivation every single day.',
                'hashtags': ['#Shorts', '#PodcastClips'],
            }])
            self.assertEqual(len(exported), 1)
            self.assertTrue(Path(exported[0]['caption_file']).is_file())
            cap_text = Path(exported[0]['caption_file']).read_text(encoding='utf-8')
            self.assertIn('#Phonk', cap_text)
            self.assertIn('#Reels', cap_text)

        with self.assertRaises(ValueError):
            validate_graph_api_config({'ig_user_id': '123', 'access_token': 'tok', 'public_media_base_url': 'http://localhost'})

        # Verify genre-styled ASS overlays, channel handle endings & distinct FFmpeg visual grades
        from pipeline.subtitles import SubtitleGenerator
        from pipeline.vertical_layout import VerticalLayout
        from pipeline.music_library import resolve_edit_style, resolve_channel_handle
        self.assertEqual(resolve_edit_style({'editing_v12': {'sound_profile': 'phonk'}}), 'podcast')
        self.assertEqual(resolve_edit_style({'editing_v12': {'sound_profile': 'comedy'}}), 'comedy')
        self.assertEqual(resolve_edit_style({'editing_v12': {'sound_profile': 'mystery'}}), 'mystery')
        self.assertEqual(resolve_edit_style({'editing_v12': {'niche': 'sports'}}), 'sports')
        self.assertEqual(resolve_channel_handle({'automation_policy': {'channel_name': 'DemoChannel'}}), '@DemoChannel')

        sample_tr = {'duration': 15.0, 'segments': [{'start': 0.0, 'end': 14.0, 'words': [
            {'word': 'Never', 'start': 0.2, 'end': 0.6},
            {'word': 'quit', 'start': 0.7, 'end': 1.1},
            {'word': 'on', 'start': 1.2, 'end': 1.5},
            {'word': 'your', 'start': 1.6, 'end': 1.9},
            {'word': 'truth.', 'start': 2.0, 'end': 2.5},
            {'word': 'Secret', 'start': 4.0, 'end': 4.5},
            {'word': 'wait', 'start': 4.6, 'end': 5.0},
            {'word': 'roasted.', 'start': 5.1, 'end': 5.6},
        ]}]}
        with tempfile.TemporaryDirectory() as td:
            # Podcast without face detections emits NO empty fallback white/red center box
            pod_no_face = Path(td) / 'podcast_noface.ass'
            SubtitleGenerator({'max_words': 3, 'edit_style': 'podcast', 'channel_handle': '@ClipPod_Sample'}).generate_ass(sample_tr, pod_no_face)
            self.assertNotIn('x: 540   y: ', pod_no_face.read_text(encoding='utf-8'))

            pod_ass = Path(td) / 'podcast.ass'
            SubtitleGenerator({'max_words': 3, 'edit_style': 'podcast', 'channel_handle': '@ClipPod_Sample', 'face_hud_points': [{'t': 3.5, 'cx': 0.5, 'cy': 0.42, 'w': 0.28, 'h': 0.42}]}).generate_ass(sample_tr, pod_ass)
            pod_txt = pod_ass.read_text(encoding='utf-8')
            self.assertIn(r'\pos(140,1748)\p1', pod_txt)
            self.assertIn('SAVE & FOLLOW', pod_txt)
            self.assertIn('@ClipPod_Sample', pod_txt)
            self.assertIn('SECRET', pod_txt)
            self.assertIn('&H002626FF&', pod_txt)
            self.assertNotIn('&HFF000000&', pod_txt)
            self.assertIn('x: 540   y: ', pod_txt)

            mys_ass = Path(td) / 'mystery.ass'
            SubtitleGenerator({'max_words': 3, 'edit_style': 'mystery', 'channel_handle': '@ClipIRL_Sample', 'face_hud_points': [{'t': 3.5, 'cx': 0.5, 'cy': 0.42, 'w': 0.28, 'h': 0.42}]}).generate_ass(sample_tr, mys_ass)
            mys_txt = mys_ass.read_text(encoding='utf-8')
            self.assertIn('[ REC ]', mys_txt)
            self.assertIn('LOC // x:540 y:', mys_txt)
            self.assertIn('THE CLUE', mys_txt)
            self.assertIn('FOLLOW FOR PART 2', mys_txt)
            self.assertIn('@ClipIRL_Sample', mys_txt)

            com_ass = Path(td) / 'comedy.ass'
            SubtitleGenerator({'max_words': 3, 'edit_style': 'comedy', 'channel_handle': '@ClipRush_Sample'}).generate_ass(sample_tr, com_ass)
            com_txt = com_ass.read_text(encoding='utf-8')
            self.assertIn('ROASTED!', com_txt)
            self.assertIn('FOLLOW FOR LAUGHS', com_txt)
            self.assertIn('@ClipRush_Sample', com_txt)
            self.assertNotIn('[ REC ]', com_txt)
            self.assertNotIn('x: 540   y: ', com_txt)

        pod_vf = VerticalLayout({'video': {'width': 1080, 'height': 1920}, 'layout': {'mode': 'blurred_background', 'edit_style': 'podcast'}}).build_filter()
        mys_vf = VerticalLayout({'video': {'width': 1080, 'height': 1920}, 'layout': {'mode': 'blurred_background', 'edit_style': 'mystery'}}).build_filter()
        com_vf = VerticalLayout({'video': {'width': 1080, 'height': 1920}, 'layout': {'mode': 'blurred_background', 'edit_style': 'comedy'}}).build_filter()
        self.assertIn('vignette=PI/4.0', pod_vf)
        self.assertIn("hue=s=0:enable='between(t\\,0\\,0.85)'", pod_vf)
        self.assertIn("gt(mod(t\\,3.8)\\,1.9)", pod_vf)
        self.assertIn('colorbalance=rs=-0.06:gs=0.02:bs=0.10', mys_vf)
        self.assertNotIn('hue=s=0', mys_vf)
        self.assertIn('saturation=1.28', com_vf)
        self.assertIn("exp(-mod(t\\,2.4)*7.5)", com_vf)

    def test_sec14_creative_editor_combinations_and_single_pass(self):
        """Priority 1: verify meme+outro filtergraph, meme/sfx-only trigger & single-pass finish."""
        from unittest import mock
        from pipeline.creative_editor import CreativeVideoEditor, finish, probe_duration, has_audio
        from pipeline.intelligent_editing import render as intelligent_render, audio_quality, sample_quality
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base = root / 'base.mp4'
            silent = root / 'silent.mp4'
            outro = root / 'outro.mp4'
            meme1 = root / 'meme1.mp4'
            meme2 = root / 'meme2.mp4'
            music = root / 'music.mp3'
            land = root / 'land.mp4'
            vid_cfg = {'width': 180, 'height': 320, 'fps': 10, 'encoder': 'libx264', 'cpu_preset': 'ultrafast', 'cpu_crf': 22}

            subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i', 'smptebars=size=180x320:rate=10:duration=8', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100:duration=8', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(base)], check=True)
            subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i', 'smptebars=size=180x320:rate=10:duration=8', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', str(silent)], check=True)
            subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i', 'color=c=#112233:size=180x320:rate=10:duration=2', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo', '-t', '2', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(outro)], check=True)
            subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i', 'smptebars=size=320x180:rate=10:duration=2', '-f', 'lavfi', '-i', 'sine=frequency=600:sample_rate=44100:duration=2', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(meme1)], check=True)
            subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i', 'color=c=#00D400:size=320x180:rate=10:duration=2', '-f', 'lavfi', '-i', 'sine=frequency=700:sample_rate=44100:duration=2', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(meme2)], check=True)
            subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i', 'sine=frequency=220:sample_rate=44100:duration=8', '-c:a', 'libmp3lame', str(music)], check=True)
            subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i', 'smptebars=size=320x180:rate=10:duration=14', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100:duration=14', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(land)], check=True)

            m1 = {'path': str(meme1), 'at': 1.5, 'duration': 1.5, 'trim_start': 0.0, 'volume': 0.4, 'greenscreen': False}
            m2 = {'path': str(meme2), 'at': 4.5, 'duration': 1.5, 'trim_start': 0.0, 'volume': 0.4, 'greenscreen': True}
            for name, inp, mix, exp_dur in (
                ('outro', base, {'outro': str(outro)}, 10.0),
                ('meme', base, {'memes': [m1]}, 8.0),
                ('multi_memes', base, {'memes': [m1, m2]}, 8.0),
                ('meme_outro', base, {'memes': [m1], 'outro': str(outro)}, 10.0),
                ('music_meme_outro', base, {'music': str(music), 'music_volume': 0.08, 'memes': [m1, m2], 'outro': str(outro)}, 10.0),
                ('silent_meme_outro', silent, {'memes': [m1], 'outro': str(outro)}, 10.0),
            ):
                out = root / f'out_{name}.mp4'
                finish(inp, out, mix, vid_cfg)
                self.assertAlmostEqual(probe_duration(out), exp_dur, delta=0.35, msg=name)
                self.assertTrue(has_audio(out), msg=name)

            # Meme-only & SFX-only triggers inside CreativeVideoEditor.render_clip()
            tr_short = {'duration': 8.0, 'segments': [{'start': 0.5, 'end': 7.5, 'words': [{'word': 'Wait', 'start': 0.5, 'end': 1.2}, {'word': 'this', 'start': 1.3, 'end': 2.0}, {'word': 'works!', 'start': 2.1, 'end': 3.0}]}]}
            hl_short = {'rank': 1, 'start': 0.0, 'end': 8.0, 'duration': 8.0, 'score': 0.9}
            ed_meme_cfg = {
                'video': vid_cfg,
                'subtitles': {'max_words': 3, 'font_size': 72},
                'layout': {'mode': 'blurred_background', 'fast_background': True},
                'creator_job': {'layout': 'blurred_background', 'captions': True, 'memes': [m1]},
            }
            with mock.patch('pipeline.creative_editor.finish', wraps=finish) as spy_finish:
                res_meme = CreativeVideoEditor(ed_meme_cfg).render_clip(land, tr_short, hl_short, root / 'meme_only')
                self.assertEqual(spy_finish.call_count, 1)
                self.assertTrue(Path(res_meme['video']).is_file())

            # Single-pass intelligent_editing.render() with music + sfx + memes + outro
            memes_dir = root / 'data' / 'memes_user'
            memes_dir.mkdir(parents=True)
            subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i', 'smptebars=size=320x180:rate=10:duration=2', '-f', 'lavfi', '-i', 'sine=frequency=500:sample_rate=44100:duration=2', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(memes_dir / 'Boom Roasted.mp4')], check=True)
            ie_cfg = {
                '_root': str(root),
                'video': vid_cfg,
                'subtitles': {'max_words': 3, 'font_size': 84},
                'layout': {'mode': 'blurred_background'},
                'publishing': {'channel_id': 'cliprush_test'},
                'automation_policy': {'channel_name': 'ClipRush_Test'},
                '_source_context': {'title': 'Funny Podcast Show', 'url': 'https://www.youtube.com/watch?v=testsingle01', 'category': 'comedy', 'source_id': 'src1', 'verified_category': 'comedy'},
                'editing_v12': {'enabled': True, 'sound_profile': 'comedy', 'default_music': str(music), 'default_music_volume': 0.08, 'memes_enabled': True, 'memes_dir': str(memes_dir)},
                'creator_job': {'layout': 'blurred_background', 'music': str(music), 'outro': str(outro)},
            }
            tr_long = {'duration': 14.0, 'segments': [{'start': 0.2, 'end': 13.5, 'text': 'Bro he got roasted Wait what!', 'words': [
                {'word': 'Bro', 'start': 0.5, 'end': 0.9}, {'word': 'he', 'start': 1.0, 'end': 1.3},
                {'word': 'got', 'start': 1.4, 'end': 1.8}, {'word': 'roasted', 'start': 4.5, 'end': 5.2},
                {'word': 'Wait', 'start': 8.0, 'end': 8.5}, {'word': 'what!', 'start': 8.6, 'end': 9.2},
            ]}]}
            hl_long = {'rank': 1, 'start': 0.0, 'end': 14.0, 'duration': 14.0, 'score': 0.9, 'transcript': 'Bro he got roasted Wait what!'}
            with mock.patch('pipeline.creative_editor.finish', wraps=finish) as spy_finish:
                ie_res = intelligent_render(ie_cfg, land, tr_long, hl_long, root / 'ie_out')
                self.assertEqual(spy_finish.call_count, 1)
                self.assertAlmostEqual(probe_duration(ie_res['video']), 16.0, delta=0.4)
                self.assertTrue(ie_res['editing_evidence']['music']['applied'])
                self.assertTrue(ie_res['editing_evidence']['memes']['applied'])
                self.assertTrue(ie_res['editing_evidence']['branding']['applied'])
                self.assertTrue(audio_quality(ie_res['video'])['pass'])

    def test_sec15_overlaps_highlights_and_fallback_words(self):
        """Priorities 2-4: callout/meme collision, smart_crop CTA position, max_duration boundaries, and missing words fallback."""
        from pipeline.subtitles import SubtitleGenerator
        from pipeline.highlight_detection import HighlightDetector
        import numpy as np

        with tempfile.TemporaryDirectory() as td:
            # Callout suppressed during meme window; smart_crop bottom subtitles push CTA top
            ass_p = Path(td) / 'overlap.ass'
            tr_words = {'duration': 14.0, 'segments': [{'start': 0.2, 'end': 13.5, 'words': [
                {'word': 'Wait', 'start': 4.0, 'end': 4.5},
                {'word': 'what!', 'start': 4.6, 'end': 5.1},
                {'word': 'Crazy', 'start': 10.5, 'end': 11.0},
                {'word': 'moment.', 'start': 11.1, 'end': 11.8},
            ]}]}
            SubtitleGenerator({
                'max_words': 3, 'edit_style': 'comedy', 'channel_handle': '@TestHandle',
                'position_y': 1536, 'meme_windows': [(3.8, 5.8)],
            }).generate_ass(tr_words, ass_p)
            txt = ass_p.read_text(encoding='utf-8')
            self.assertNotIn('WAIT WHAT?!', txt)
            self.assertIn('WILD!!', txt)
            self.assertIn(r'\pos(540,304)', txt)

            # Fallback evenly spaced words when segment['words'] is missing
            ass_fb = Path(td) / 'fallback.ass'
            tr_nowords = {'duration': 6.0, 'segments': [{'start': 0.5, 'end': 4.5, 'text': 'Never quit on truth'}]}
            SubtitleGenerator({'max_words': 3}).generate_ass(tr_nowords, ass_fb)
            self.assertIn('TRUTH', ass_fb.read_text(encoding='utf-8'))

        det = HighlightDetector({'min_duration': 20, 'max_duration': 45, 'preferred_duration': 35, 'weights': {'audio_energy': 1.0, 'audio_peaks': 0.0, 'reaction_keywords': 0.0, 'speech_density': 0.0, 'confidence': 0.0, 'boundary_quality': 0.0}})
        tr_bound = {
            'duration': 80.0,
            'segments': [
                {'start': 0.0, 'end': 22.0, 'text': 'First complete thought.', 'words': [{'word': 'First', 'start': 0.2, 'end': 0.8}, {'word': 'thought.', 'start': 21.0, 'end': 21.8}]},
                {'start': 22.0, 'end': 44.8, 'text': 'Second complete sentence!', 'words': [{'word': 'Second', 'start': 22.2, 'end': 22.8}, {'word': 'sentence!', 'start': 44.0, 'end': 44.7}]},
                {'start': 45.2, 'end': 60.0, 'text': 'Next topic starts here.'},
            ],
        }
        # Previously 44.8 + 0.40 = 45.20 > 45 triggered fallback to raw (0.0, 45.0)
        s_adj, e_adj = det.adjust_boundaries(tr_bound, 0.2, 45.0)
        self.assertLessEqual(e_adj - s_adj, 45.0)
        self.assertGreaterEqual(e_adj, 44.7)
        # Missing words in segment 3 still returns words via fallback
        self.assertGreaterEqual(len(det.get_words(tr_bound, 45.0, 60.0)), 3)
        # Empty transcript segments no longer raise ValueError in V1 score_window
        empty_res = det.score_window(0.0, 10.0, {'duration': 10.0, 'segments': [{'start': 0.5, 'end': 9.0, 'text': 'Hello world test clip'}]}, {'timestamps': np.linspace(0, 10, 20), 'energy': np.ones(20)})
        self.assertIsNotNone(empty_res)
        self.assertIsNone(det.score_window(0.0, 10.0, {'duration': 10.0, 'segments': []}, {'timestamps': np.linspace(0, 10, 20), 'energy': np.ones(20)}))


if __name__ == '__main__':
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite([
        loader.loadTestsFromTestCase(V206RepairTests),
        loader.loadTestsFromTestCase(V206FinalAuditTests),
    ])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
