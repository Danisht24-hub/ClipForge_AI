"""Offline regression tests for official Meta Graph API Instagram Reels auto-upload."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import requests
import yaml

from pipeline.automation_ui import apply, page
from pipeline.channel_lifecycle import lock_paths, resolve_config_paths
from pipeline.channel_profiles import create_profile
from pipeline.instagram_publisher import (
    InstagramLedger,
    InstagramPublishingWorker,
    MetaReelsUploader,
    ig_connection_summary,
    read_ig_credentials,
    save_ig_credentials,
    verify_ig_connection,
)
from pipeline.lifecycle import Cleanup
from pipeline.master_dashboard import check_isolation, profile_configs
from pipeline.orchestrator import ClipForgeOrchestrator
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or (json.dumps(payload) if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _FakeMetaSession:
    """Simulated Meta Graph + rupload HTTP transport (zero external calls)."""

    def __init__(self, mode="ok"):
        self.mode = mode
        self.calls = []
        self.uploaded_bytes = 0

    def get(self, url, params=None, timeout=None):
        self.calls.append(("GET", url, params))
        if self.mode == "verify_mismatch" and url.endswith("/17841400112233445"):
            return _FakeResponse(200, {"id": "99999999999999999", "username": "wrong_acc"})
        if url.endswith("/17841400112233445"):
            return _FakeResponse(200, {"id": "17841400112233445", "username": "cliprush_test"})
        if "/container_123" in url:
            return _FakeResponse(200, {"status_code": "FINISHED", "status": "ok"})
        if "/media_999" in url:
            return _FakeResponse(200, {"id": "media_999", "permalink": "https://www.instagram.com/reel/TEST123/"})
        return _FakeResponse(404, {"error": {"message": "unexpected get"}})

    def post(self, url, data=None, headers=None, timeout=None):
        if url.startswith("https://rupload.facebook.com/"):
            body = data.read() if hasattr(data, "read") else (data or b"")
            self.uploaded_bytes = len(body)
            self.calls.append(("POST_BINARY", url, headers, self.uploaded_bytes))
            return _FakeResponse(200, {"success": True})
        self.calls.append(("POST", url, data))
        if url.endswith("/17841400112233445/media"):
            if self.mode == "rate_limit_init":
                return _FakeResponse(429, {"error": {"code": 4, "message": "App request limit reached"}})
            return _FakeResponse(
                200,
                {
                    "id": "container_123",
                    "uri": "https://rupload.facebook.com/ig-api-upload/v22.0/container_123",
                },
            )
        if url.endswith("/17841400112233445/media_publish"):
            if self.mode == "ambiguous_timeout":
                raise requests.Timeout("read timed out waiting for publish")
            if self.mode == "publish_500":
                return _FakeResponse(502, {"error": {"code": 2, "message": "Upstream timeout"}})
            return _FakeResponse(200, {"id": "media_999"})
        return _FakeResponse(400, {"error": {"message": "bad url"}})


def _base_config(root: Path, channel_id="cliprush_test", ig_uid="17841400112233445"):
    pdir = root / "data" / "profiles" / channel_id
    (pdir / "database").mkdir(parents=True, exist_ok=True)
    (pdir / "logs" / "orchestrator").mkdir(parents=True, exist_ok=True)
    (pdir / "processing").mkdir(parents=True, exist_ok=True)
    (pdir / "publishing_store").mkdir(parents=True, exist_ok=True)
    sources = pdir / "sources.yaml"
    sources.write_text("version: 1\nsources: []\n", encoding="utf-8")
    return {
        "project": {"name": "ClipForge AI", "version": "1.2.0-alpha"},
        "pipeline": {"version": "1.2.0-alpha", "paths": {"clips": str(pdir / "clips")}},
        "source_acquisition": "legacy_development",
        "privacy_notice": {"version": 1, "acknowledged_at": "2026-12-31T00:00:00+00:00"},
        "source_monitor": {"enabled": False, "sources_file": str(sources), "database_path": str(pdir / "database" / "source_registry.db")},
        "processing": {"enabled": False, "database_path": str(pdir / "database" / "processing_queue.db"), "workspace_directory": str(pdir / "processing"), "log_directory": str(pdir / "logs" / "processing")},
        "publishing": {
            "enabled": True,
            "auto_upload": False,  # Intentionally OFF for YouTube!
            "channel_id": channel_id,
            "database_path": str(pdir / "database" / "publishing_queue.db"),
            "storage_directory": str(pdir / "publishing_store"),
            "worker_lock": str(pdir / "database" / "publishing_worker.lock"),
            "log_directory": str(pdir / "logs"),
            "max_uploads_per_day": 3,
            "upload_interval_hours": 4,
        },
        "youtube": {
            "expected_channel_id": "UC" + "a" * 22,
            "client_secrets": str(root / "credentials" / "profiles" / channel_id / "client_secrets.json"),
            "token_path": str(root / "credentials" / "profiles" / channel_id / "token.json"),
        },
        "instagram": {
            "enabled": True,
            "auto_upload": True,
            "pause_uploads": False,
            "ig_user_id": ig_uid,
            "max_uploads_per_day": 3,
            "upload_interval_hours": 4,
            "api_version": "v22.0",
            "share_to_feed": True,
            "token_path": f"credentials/profiles/{channel_id}/ig_token.json",
            "worker_lock": f"data/profiles/{channel_id}/database/instagram_worker.lock",
        },
        "editing_v12": {
            "enabled": False,
            "pause_uploads": True,  # Intentionally PAUSED for YouTube!
            "niche": "comedy",
        },
        "lifecycle": {"schedule": False, "cleanup": False, "protect": False},
        "orchestrator": {
            "enabled": True,
            "instance_lock": str(pdir / "database" / "orchestrator.lock"),
            "state_file": str(pdir / "database" / "orchestrator_state.json"),
            "log_directory": str(pdir / "logs" / "orchestrator"),
            "services": {},
        },
        "network": {"enabled": False},
    }


def _make_fake_mp4(path: Path, size: int = 4096) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x01" * (size - 12))
    return path


class TestInstagramAutoUpload(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.orig_cwd = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.orig_cwd)

    def _close_worker_logs(self, worker):
        for h in list(worker.logger.handlers):
            h.close()
            worker.logger.removeHandler(h)

    def test_01_encrypted_token_store_verify_and_redaction(self):
        cfg = _base_config(self.root)
        tok_path = self.root / cfg["instagram"]["token_path"]
        secret = "EAAG_TEST_SUPER_SECRET_TOKEN_VALUE_123456"
        save_ig_credentials(tok_path, "17841400112233445", secret)
        raw_disk = tok_path.read_bytes()
        if os.name == "nt":
            self.assertTrue(raw_disk.startswith(b"CLIPFORGE-DPAPI-1\n"))
            self.assertNotIn(secret.encode(), raw_disk)

        creds = read_ig_credentials(cfg, root=self.root)
        self.assertEqual(creds["access_token"], secret)
        summary = ig_connection_summary(cfg, root=self.root)
        self.assertEqual(summary["state"], "connected")
        self.assertNotIn(secret, json.dumps(summary))

        sess = _FakeMetaSession("ok")
        res = verify_ig_connection(cfg, root=self.root, session=sess)
        self.assertTrue(res["ok"])
        self.assertEqual(res["username"], "cliprush_test")

        bad_sess = _FakeMetaSession("verify_mismatch")
        with self.assertRaises(Exception):
            verify_ig_connection(cfg, root=self.root, session=bad_sess)

    def test_02_resumable_binary_upload_independent_from_youtube_pause_and_daily_budget(self):
        cfg = _base_config(self.root)
        tok_path = self.root / cfg["instagram"]["token_path"]
        save_ig_credentials(tok_path, "17841400112233445", "EAAG_VALID_TEST_TOKEN_9876543210")

        q = PublishingQueue(cfg["publishing"]["database_path"])
        c1 = _make_fake_mp4(self.root / "clips" / "c1.mp4", 4096)
        c2 = _make_fake_mp4(self.root / "clips" / "c2.mp4", 4096)
        # Status pending_review AND YouTube pause_uploads=True, auto_upload=False!
        q.add_clip({"clip_id": "c1", "video_path": str(c1), "title": "Funny moment", "hashtags": ["#Shorts", "#comedy"], "duration": 25.0}, channel_id="cliprush_test")
        q.add_clip({"clip_id": "c2", "video_path": str(c2), "title": "Second moment", "hashtags": ["#Shorts"], "duration": 30.0}, channel_id="cliprush_test")

        sess = _FakeMetaSession("ok")
        worker = InstagramPublishingWorker(cfg, session=sess)
        worker.uploader.poll_interval = 0.01
        self.addCleanup(self._close_worker_logs, worker)

        self.assertEqual(worker.process_once(execute=False), "dry_run")
        self.assertEqual(worker.process_once(execute=True), "published")
        # Immediate second run hits 4-hour spacing cooldown!
        self.assertEqual(worker.process_once(execute=True), "cooldown")

        bin_calls = [c for c in sess.calls if c[0] == "POST_BINARY"]
        self.assertEqual(len(bin_calls), 1)
        self.assertEqual(bin_calls[0][1], "https://rupload.facebook.com/ig-api-upload/v22.0/container_123")
        self.assertEqual(bin_calls[0][2]["offset"], "0")
        self.assertEqual(bin_calls[0][2]["file_size"], "4096")
        self.assertTrue(bin_calls[0][2]["Authorization"].startswith("OAuth "))
        self.assertEqual(bin_calls[0][3], 4096)

        row = worker.ledger.find_by_clip(q.get_clips()[0]["video_hash"], "cliprush_test", "17841400112233445")
        self.assertEqual(row["status"], "published")
        self.assertEqual(row["ig_media_id"], "media_999")
        self.assertEqual(row["ig_permalink"], "https://www.instagram.com/reel/TEST123/")

    def test_03_ambiguous_media_publish_holds_for_reconciliation_never_double_posts(self):
        cfg = _base_config(self.root)
        tok_path = self.root / cfg["instagram"]["token_path"]
        save_ig_credentials(tok_path, "17841400112233445", "EAAG_VALID_TEST_TOKEN_9876543210")

        q = PublishingQueue(cfg["publishing"]["database_path"])
        c1 = _make_fake_mp4(self.root / "clips" / "ambig.mp4", 4096)
        q.add_clip({"clip_id": "ambig", "video_path": str(c1), "title": "Ambiguous timeout", "duration": 22.0}, channel_id="cliprush_test")

        sess = _FakeMetaSession("ambiguous_timeout")
        worker = InstagramPublishingWorker(cfg, session=sess)
        worker.uploader.poll_interval = 0.01
        self.addCleanup(self._close_worker_logs, worker)

        self.assertEqual(worker.process_once(execute=True), "reconciliation_required")
        # Next cycle must NOT open a second container for the same clip!
        self.assertEqual(worker.process_once(execute=True), "idle")
        init_calls = [c for c in sess.calls if c[0] == "POST" and c[1].endswith("/media")]
        self.assertEqual(len(init_calls), 1)

    def test_04_rate_limit_pauses_without_failing_clip(self):
        cfg = _base_config(self.root)
        tok_path = self.root / cfg["instagram"]["token_path"]
        save_ig_credentials(tok_path, "17841400112233445", "EAAG_VALID_TEST_TOKEN_9876543210")
        q = PublishingQueue(cfg["publishing"]["database_path"])
        c1 = _make_fake_mp4(self.root / "clips" / "rl.mp4", 4096)
        q.add_clip({"clip_id": "rl", "video_path": str(c1), "title": "Rate limit", "duration": 22.0}, channel_id="cliprush_test")

        worker = InstagramPublishingWorker(cfg, session=_FakeMetaSession("rate_limit_init"))
        self.addCleanup(self._close_worker_logs, worker)
        self.assertEqual(worker.process_once(execute=True), "rate_limited")
        row = worker.ledger.find_by_clip(q.get_clips()[0]["video_hash"], "cliprush_test", "17841400112233445")
        self.assertEqual(row["status"], "retry_wait")

    def test_05_youtube_cleanup_retains_pending_ig_clip_until_ig_published(self):
        cfg = _base_config(self.root)
        cfg["lifecycle"]["cleanup"] = True
        pdir = self.root / "data" / "profiles" / "cliprush_test"
        job_clip = _make_fake_mp4(pdir / "processing" / "job_1" / "attempt_01" / "clips" / "c1.mp4", 4096)
        q = PublishingQueue(cfg["publishing"]["database_path"])
        q.add_clip({"clip_id": "c1", "video_path": str(job_clip), "title": "Clip", "duration": 25.0}, channel_id="cliprush_test", auto_approve=True)
        clip_row = q.get_clips()[0]
        qid = clip_row["id"]
        rec = UploadRecoveryManager(cfg["publishing"]["database_path"])
        rec.begin_attempt(queue_id=qid, stored_path=job_clip, video_hash=clip_row["video_hash"], total_bytes=4096, destination_channel_id=cfg["youtube"]["expected_channel_id"], privacy_status="private")
        rec.mark_completed(qid, "YTVID123")

        cleaner = Cleanup(cfg, q, rec)
        self.assertEqual(cleaner.candidates(), [])  # Held while IG upload not yet done!

        ledger = InstagramLedger(cfg["publishing"]["database_path"])
        row = ledger.begin_attempt(queue_id=qid, channel_id="cliprush_test", clip_id="c1", video_hash=clip_row["video_hash"], ig_user_id="17841400112233445", caption="cap")
        ledger.mark_published(row["id"], "media_1")
        self.assertEqual(len(cleaner.candidates()), 1)

    def test_06_orchestrator_profile_isolation_and_automation_ui_no_secret_leak(self):
        tmpl = _base_config(self.root)
        p1 = create_profile(self.root, "rush", "UC" + "b" * 22, tmpl, require_consent=False, portable_paths=True)
        p2 = create_profile(self.root, "irl", "UC" + "c" * 22, tmpl, require_consent=False, portable_paths=True)
        self.assertTrue(check_isolation(profile_configs(self.root)))

        cfg_p1 = yaml.safe_load(p1.read_text(encoding="utf-8"))
        cfg_p1["privacy_notice"] = {"version": 1, "acknowledged_at": "2026-12-31T00:00:00+00:00"}
        p1.write_text(yaml.safe_dump(cfg_p1, sort_keys=False), encoding="utf-8")

        app = SimpleNamespace(
            root=self.root,
            config_path=p1,
            original=p1.read_bytes(),
            config=resolve_config_paths(self.root, cfg_p1),
            pub=resolve_config_paths(self.root, cfg_p1)["publishing"],
            proc=resolve_config_paths(self.root, cfg_p1)["processing"],
            source=resolve_config_paths(self.root, cfg_p1)["source_monitor"],
            orch=resolve_config_paths(self.root, cfg_p1)["orchestrator"],
            queue=PublishingQueue(resolve_config_paths(self.root, cfg_p1)["publishing"]["database_path"]),
            channel="rush",
            token="csrf",
            allow_control=True,
            control_lock=__import__("threading").RLock(),
            child=None,
            oauth_running=False,
            _cleanup_exited=lambda: None,
        )
        secret_tok = "EAAG_PRIVATE_SECRET_NEVER_EXPOSE_IN_HTML_999"
        apply(app, {
            "action": "save_instagram",
            "ig_user_id": "17841400998877665",
            "ig_access_token": secret_tok,
            "ig_daily": "4",
            "ig_interval": "3",
            "ig_share_to_feed": "yes",
            "ig_enabled": "yes",
            "ig_auto_upload": "yes",
            "confirm_ig_auto": "yes",
        })
        saved_yaml = p1.read_text(encoding="utf-8")
        self.assertNotIn(secret_tok, saved_yaml)
        html_out = page(app)
        self.assertNotIn(secret_tok, html_out)
        self.assertIn("17841400998877665", html_out)

        orch = ClipForgeOrchestrator(p1)
        self.assertTrue(orch.services["instagram_worker"].enabled)
        self.assertIn("instagram_service.py", orch.services["instagram_worker"].command)
        self.assertTrue(any(p.name == "instagram_worker.lock" for p in lock_paths(self.root, app.config)))

        # Duplicate IG User ID across active profiles is refused!
        cfg_p2 = yaml.safe_load(p2.read_text(encoding="utf-8"))
        cfg_p2["instagram"]["enabled"] = True
        cfg_p2["instagram"]["ig_user_id"] = "17841400998877665"
        p2.write_text(yaml.safe_dump(cfg_p2, sort_keys=False), encoding="utf-8")
        with self.assertRaises(ValueError):
            check_isolation(profile_configs(self.root))

        apply(app, {"action": "disconnect_instagram"})
        self.assertFalse((self.root / "credentials" / "profiles" / "rush" / "ig_token.json").exists())

    def test_07_master_shutdown_action_and_control_restart_syntax(self):
        import importlib.util
        import py_compile
        from pipeline.master_dashboard import Master

        py_compile.compile(str(Path(self.orig_cwd) / "ClipForge_Control.pyw"), doraise=True)
        pdir = self.root / "data" / "profiles" / "rush"
        tmpl = _base_config(self.root)
        create_profile(self.root, "rush", "UC" + "b" * 22, tmpl, require_consent=False, portable_paths=True)
        m = Master(self.root, port=8991)
        try:
            msg = m.action({"action": "shutdown_master", "profile": ""})
            self.assertIn("shutting down cleanly", msg.lower())
        finally:
            m.close()


if __name__ == "__main__":
    unittest.main()
