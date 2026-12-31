"""Official Meta Instagram Graph API Reels auto-publisher and isolated worker.

Supports unattended local-file direct binary uploads via Meta's resumable
upload endpoint (``rupload.facebook.com``) as well as optional HTTPS
``video_url`` uploads. Tokens are encrypted with ClipForge's ``token_store``
(Windows DPAPI / owner-only permissions on POSIX) and never logged.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from pipeline.application_lock import ApplicationLock
from pipeline.instagram_export import build_ig_caption
from pipeline.music_library import resolve_sound_profile
from pipeline.token_store import (
    TokenStorageError,
    acquire_token_lock,
    inprocess_token_mutex,
    read_token,
    save_token,
)

DEFAULT_GRAPH_VERSION = "v22.0"
DEFAULT_POLL_INTERVAL_SECONDS = 5.0
DEFAULT_POLL_TIMEOUT_SECONDS = 180.0
MAX_CAPTION_CHARS = 2200
MAX_REEL_BYTES = 1024 * 1024 * 1024  # 1 GiB Meta Reels ceiling
RATE_LIMIT_CODES = {4, 17, 32, 613}
AUTH_ERROR_CODES = {102, 190}
RETRYABLE_HTTP_STATUSES = {429, 500, 502, 503, 504}
VALID_IG_STATUSES = {
    "pending",
    "initializing",
    "uploaded_binary",
    "retry_wait",
    "published",
    "reconciliation_required",
    "failed",
    "skipped",
}


class InstagramError(RuntimeError):
    """Base error for Instagram Graph API operations."""

    def __init__(self, message: str, *, code: int | None = None, http_status: int | None = None,
                 retryable: bool = False, rate_limited: bool = False,
                 auth_error: bool = False, ambiguous: bool = False):
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.retryable = retryable
        self.rate_limited = rate_limited
        self.auth_error = auth_error
        self.ambiguous = ambiguous


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso(dt: datetime | None = None) -> str:
    return (dt or _utc_now()).isoformat()


def sanitize_graph_error(text: Any) -> str:
    """Redact potential bearer/access tokens from error strings."""
    raw = str(text or "")
    raw = re.sub(r"(access_token=)[^&\s\"']+", r"\1[REDACTED]", raw, flags=re.I)
    raw = re.sub(r"(Bearer|OAuth)\s+[A-Za-z0-9_.\-|]+", r"\1 [REDACTED]", raw, flags=re.I)
    return raw[:280]


def _graph_base(api_version: str | None = None) -> str:
    ver = str(api_version or DEFAULT_GRAPH_VERSION).strip()
    if not re.fullmatch(r"v\d+\.\d+", ver):
        ver = DEFAULT_GRAPH_VERSION
    return f"https://graph.facebook.com/{ver}"


def default_ig_token_path(config: dict[str, Any], root: Path | None = None) -> Path:
    """Return resolved path to this profile's isolated Instagram token file."""
    base_root = Path(root).resolve() if root else Path.cwd().resolve()
    ig = config.get("instagram", {}) if isinstance(config, dict) else {}
    raw = ig.get("token_path")
    if raw:
        from pipeline.channel_lifecycle import local_path
        return local_path(base_root, raw)
    channel = str(config.get("publishing", {}).get("channel_id", "default"))
    if channel and channel != "default":
        return (base_root / "credentials" / "profiles" / channel / "ig_token.json").resolve()
    return (base_root / "credentials" / "ig_token.json").resolve()


def read_ig_credentials(config: dict[str, Any], root: Path | None = None) -> dict[str, Any]:
    """Load IG credentials from DPAPI token store (or explicit config fallback)."""
    ig = config.get("instagram", {}) if isinstance(config, dict) else {}
    ig_user_id = str(ig.get("ig_user_id") or "").strip()
    inline_token = str(ig.get("access_token") or "").strip()
    api_version = str(ig.get("api_version") or DEFAULT_GRAPH_VERSION).strip() or DEFAULT_GRAPH_VERSION
    token_path = default_ig_token_path(config, root=root)

    stored: dict[str, Any] = {}
    if token_path.exists():
        with inprocess_token_mutex(token_path), acquire_token_lock(token_path):
            stored = read_token(token_path)

    token = inline_token or str(stored.get("access_token") or "").strip()
    uid = ig_user_id or str(stored.get("ig_user_id") or "").strip()
    return {
        "ig_user_id": uid,
        "access_token": token,
        "username": str(stored.get("username") or ig.get("account_name") or "").strip(),
        "api_version": str(stored.get("api_version") or api_version),
        "verified_at": stored.get("verified_at"),
        "token_path": str(token_path),
        "has_token_file": token_path.exists(),
    }


def save_ig_credentials(
    token_path: Path,
    ig_user_id: str,
    access_token: str,
    *,
    username: str = "",
    api_version: str = DEFAULT_GRAPH_VERSION,
    verified_at: str | None = None,
) -> Path:
    """Persist Instagram credentials encrypted via ``token_store``."""
    uid = str(ig_user_id or "").strip()
    tok = str(access_token or "").strip()
    if not uid or not re.fullmatch(r"\d{5,30}", uid):
        raise ValueError("Instagram User ID must be a numeric Meta Graph IG User ID.")
    if not tok or len(tok) < 16:
        raise ValueError("Instagram access token looks invalid or empty.")
    payload = {
        "ig_user_id": uid,
        "access_token": tok,
        "username": str(username or "").strip().lstrip("@")[:64],
        "api_version": str(api_version or DEFAULT_GRAPH_VERSION),
        "verified_at": verified_at or "",
        "updated_at": _utc_iso(),
    }
    target = Path(token_path)
    with inprocess_token_mutex(target), acquire_token_lock(target):
        save_token(target, payload)
    return target


def ig_connection_summary(config: dict[str, Any], root: Path | None = None) -> dict[str, Any]:
    """Non-secret status dict for dashboards (never exposes token strings)."""
    ig = config.get("instagram", {}) if isinstance(config, dict) else {}
    token_path = default_ig_token_path(config, root=root)
    enabled = ig.get("enabled") is True
    auto_upload = ig.get("auto_upload") is True
    paused = ig.get("pause_uploads") is True
    state = "not_configured"
    msg = "Instagram auto-upload not configured."
    username = str(ig.get("account_name") or "").strip()
    uid = str(ig.get("ig_user_id") or "").strip()
    verified_at = ""
    try:
        creds = read_ig_credentials(config, root=root)
        uid = creds["ig_user_id"] or uid
        username = creds["username"] or username
        verified_at = str(creds.get("verified_at") or "")
        if creds["access_token"] and uid:
            label = f"@{username}" if username else f"IG ID {uid}"
            if not enabled:
                state = "connected_disabled"
                msg = f"Saved token for {label}; Instagram auto-upload is disabled."
            elif paused:
                state = "paused"
                msg = f"Connected to {label}; IG uploads paused."
            elif auto_upload:
                state = "connected"
                msg = f"Ready for automatic Reels upload to {label}."
            else:
                state = "connected_manual"
                msg = f"Connected to {label}; auto-upload off."
        elif uid:
            state = "missing_token"
            msg = f"IG User ID {uid} set, but no saved access token found."
    except (TokenStorageError, OSError, ValueError, RuntimeError) as exc:
        state = "token_error"
        msg = f"Saved Instagram token unreadable: {sanitize_graph_error(exc)}"
    return {
        "state": state,
        "message": msg,
        "enabled": enabled,
        "auto_upload": auto_upload,
        "paused": paused,
        "ig_user_id": uid,
        "username": username,
        "verified_at": verified_at,
        "has_token": state not in ("not_configured", "missing_token", "token_error"),
        "token_path": str(token_path),
    }


def _parse_graph_error(response: requests.Response) -> tuple[int | None, str]:
    try:
        data = response.json()
    except Exception:
        return None, sanitize_graph_error(response.text or f"HTTP {response.status_code}")
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        code = err.get("code")
        sub = err.get("error_subcode")
        msg = err.get("error_user_msg") or err.get("message") or str(data)
        suffix = f" (code={code}" + (f", sub={sub})" if sub else ")")
        return (int(code) if isinstance(code, int) else None), sanitize_graph_error(f"{msg}{suffix}")
    return None, sanitize_graph_error(str(data))


def verify_ig_connection(
    config: dict[str, Any],
    *,
    root: Path | None = None,
    session: requests.Session | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Verify saved Meta Graph credentials against /{ig_user_id} and record username."""
    creds = read_ig_credentials(config, root=root)
    uid = creds["ig_user_id"]
    token = creds["access_token"]
    if not uid or not token:
        raise InstagramError("Missing IG User ID or access token.", auth_error=True)

    http = session or requests.Session()
    url = f"{_graph_base(creds['api_version'])}/{uid}"
    try:
        resp = http.get(
            url,
            params={"fields": "id,username", "access_token": token},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise InstagramError(
            f"Could not reach Meta Graph API: {sanitize_graph_error(exc)}",
            retryable=True,
        ) from exc

    if resp.status_code != 200:
        code, msg = _parse_graph_error(resp)
        raise InstagramError(
            f"Meta Graph verification failed: {msg}",
            code=code,
            http_status=resp.status_code,
            rate_limited=(resp.status_code == 429 or code in RATE_LIMIT_CODES),
            auth_error=(resp.status_code in (401, 403) or code in AUTH_ERROR_CODES),
            retryable=(resp.status_code in RETRYABLE_HTTP_STATUSES),
        )

    payload = resp.json()
    remote_id = str(payload.get("id") or "").strip()
    if remote_id and remote_id != uid:
        raise InstagramError(
            f"Meta Graph returned IG ID {remote_id}, expected {uid}.",
            auth_error=True,
        )
    username = str(payload.get("username") or "").strip()
    verified_at = _utc_iso()
    if creds["has_token_file"]:
        save_ig_credentials(
            Path(creds["token_path"]),
            uid,
            token,
            username=username,
            api_version=creds["api_version"],
            verified_at=verified_at,
        )
    return {
        "ok": True,
        "ig_user_id": uid,
        "username": username,
        "verified_at": verified_at,
    }


def exchange_long_lived_token(
    app_id: str,
    app_secret: str,
    short_token: str,
    *,
    api_version: str = DEFAULT_GRAPH_VERSION,
    session: requests.Session | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Exchange a short-lived Meta User token for a 60-day long-lived token (free)."""
    aid = str(app_id or "").strip()
    sec = str(app_secret or "").strip()
    tok = str(short_token or "").strip()
    if not aid or not sec or not tok:
        raise ValueError("App ID, App Secret, and Short Token are required for token exchange.")
    http = session or requests.Session()
    url = f"{_graph_base(api_version)}/oauth/access_token"
    resp = http.get(
        url,
        params={
            "grant_type": "fb_exchange_token",
            "client_id": aid,
            "client_secret": sec,
            "fb_exchange_token": tok,
        },
        timeout=timeout,
    )
    if resp.status_code != 200:
        code, msg = _parse_graph_error(resp)
        raise InstagramError(f"Long-lived token exchange failed: {msg}", code=code, http_status=resp.status_code)
    data = resp.json()
    new_tok = str(data.get("access_token") or "").strip()
    if not new_tok:
        raise InstagramError("Meta Graph token exchange returned no access_token.")
    return {
        "access_token": new_tok,
        "token_type": data.get("token_type", "bearer"),
        "expires_in": data.get("expires_in"),
    }


class InstagramLedger:
    """SQLite state & duplicate ledger stored alongside the profile publishing DB."""

    def __init__(self, database_path: str | Path = "database/publishing_queue.db"):
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize_database()

    @contextmanager
    def connect(self):
        con = sqlite3.connect(self.database_path, timeout=30)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def initialize_database(self):
        with self.connect() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS instagram_uploads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    queue_id INTEGER,
                    channel_id TEXT NOT NULL,
                    clip_id TEXT NOT NULL,
                    video_hash TEXT NOT NULL,
                    ig_user_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    container_id TEXT,
                    upload_uri TEXT,
                    ig_media_id TEXT,
                    ig_permalink TEXT,
                    caption TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_retry_at TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    published_at TEXT,
                    UNIQUE(video_hash, channel_id, ig_user_id)
                )
                """
            )
            con.execute(
                "CREATE INDEX IF NOT EXISTS idx_ig_uploads_status ON instagram_uploads(channel_id, status)"
            )
            con.execute(
                "CREATE INDEX IF NOT EXISTS idx_ig_uploads_pub ON instagram_uploads(channel_id, ig_user_id, published_at)"
            )

    def get_row(self, row_id: int) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute("SELECT * FROM instagram_uploads WHERE id = ?", (row_id,)).fetchone()
        return dict(row) if row else None

    def find_by_clip(self, video_hash: str, channel_id: str, ig_user_id: str) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute(
                "SELECT * FROM instagram_uploads WHERE video_hash = ? AND channel_id = ? AND ig_user_id = ?",
                (video_hash, channel_id, ig_user_id),
            ).fetchone()
        return dict(row) if row else None

    def begin_attempt(
        self,
        *,
        queue_id: int | None,
        channel_id: str,
        clip_id: str,
        video_hash: str,
        ig_user_id: str,
        caption: str,
    ) -> dict[str, Any]:
        now = _utc_iso()
        with self.connect() as con:
            existing = con.execute(
                "SELECT * FROM instagram_uploads WHERE video_hash = ? AND channel_id = ? AND ig_user_id = ?",
                (video_hash, channel_id, ig_user_id),
            ).fetchone()
            if existing is None:
                cur = con.execute(
                    """
                    INSERT INTO instagram_uploads (
                        queue_id, channel_id, clip_id, video_hash, ig_user_id,
                        status, caption, attempts, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'initializing', ?, 1, ?, ?)
                    """,
                    (queue_id, channel_id, clip_id, video_hash, ig_user_id, caption, now, now),
                )
                row = con.execute("SELECT * FROM instagram_uploads WHERE id = ?", (cur.lastrowid,)).fetchone()
                return dict(row)
            cur_status = existing["status"]
            if cur_status in ("published", "reconciliation_required"):
                raise InstagramError(
                    f"Clip {clip_id} already has IG status '{cur_status}'; refusing duplicate attempt.",
                    ambiguous=(cur_status == "reconciliation_required"),
                )
            con.execute(
                """
                UPDATE instagram_uploads
                SET status = CASE WHEN container_id IS NOT NULL AND status = 'uploaded_binary' THEN 'uploaded_binary' ELSE 'initializing' END,
                    caption = ?,
                    attempts = attempts + 1,
                    next_retry_at = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (caption, now, existing["id"]),
            )
            row = con.execute("SELECT * FROM instagram_uploads WHERE id = ?", (existing["id"],)).fetchone()
            return dict(row)

    def save_container(self, row_id: int, container_id: str, upload_uri: str | None = None):
        with self.connect() as con:
            con.execute(
                "UPDATE instagram_uploads SET container_id = ?, upload_uri = ?, updated_at = ? WHERE id = ?",
                (container_id, upload_uri, _utc_iso(), row_id),
            )

    def mark_binary_uploaded(self, row_id: int):
        with self.connect() as con:
            con.execute(
                "UPDATE instagram_uploads SET status = 'uploaded_binary', updated_at = ? WHERE id = ?",
                (_utc_iso(), row_id),
            )

    def mark_published(self, row_id: int, ig_media_id: str, permalink: str | None = None):
        now = _utc_iso()
        with self.connect() as con:
            con.execute(
                """
                UPDATE instagram_uploads
                SET status = 'published',
                    ig_media_id = ?,
                    ig_permalink = ?,
                    last_error = NULL,
                    next_retry_at = NULL,
                    updated_at = ?,
                    published_at = ?
                WHERE id = ?
                """,
                (ig_media_id, permalink or "", now, now, row_id),
            )

    def mark_reconciliation_required(self, row_id: int, reason: str):
        with self.connect() as con:
            con.execute(
                """
                UPDATE instagram_uploads
                SET status = 'reconciliation_required',
                    last_error = ?,
                    next_retry_at = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (sanitize_graph_error(reason), _utc_iso(), row_id),
            )

    def record_failure(
        self,
        row_id: int,
        error: str,
        *,
        retryable: bool,
        max_attempts: int = 5,
        retry_delay_seconds: int = 120,
        max_retry_delay_seconds: int = 3600,
        clear_container: bool = False,
    ) -> str:
        row = self.get_row(row_id)
        if row is None:
            return "failed"
        attempts = int(row["attempts"] or 1)
        if not retryable or attempts >= max_attempts:
            status = "failed"
            next_retry = None
        else:
            status = "retry_wait"
            delay = min(retry_delay_seconds * (2 ** max(0, attempts - 1)), max_retry_delay_seconds)
            next_retry = (_utc_now() + timedelta(seconds=delay)).isoformat()
        with self.connect() as con:
            if clear_container:
                con.execute(
                    """
                    UPDATE instagram_uploads
                    SET status = ?, container_id = NULL, upload_uri = NULL,
                        next_retry_at = ?, last_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status, next_retry, sanitize_graph_error(error), _utc_iso(), row_id),
                )
            else:
                con.execute(
                    """
                    UPDATE instagram_uploads
                    SET status = ?, next_retry_at = ?, last_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status, next_retry, sanitize_graph_error(error), _utc_iso(), row_id),
                )
        return status

    def published_history(self, channel_id: str, ig_user_id: str) -> list[datetime]:
        with self.connect() as con:
            rows = con.execute(
                """
                SELECT published_at FROM instagram_uploads
                WHERE channel_id = ? AND ig_user_id = ? AND status = 'published' AND published_at IS NOT NULL
                ORDER BY published_at DESC
                """,
                (channel_id, ig_user_id),
            ).fetchall()
        out = []
        for r in rows:
            try:
                out.append(datetime.fromisoformat(r["published_at"]))
            except (ValueError, TypeError):
                pass
        return out

    def pending_retry_rows(self, channel_id: str, ig_user_id: str, now: datetime | None = None) -> list[dict[str, Any]]:
        ref = now or _utc_now()
        with self.connect() as con:
            rows = con.execute(
                "SELECT * FROM instagram_uploads WHERE channel_id = ? AND ig_user_id = ? AND status = 'retry_wait' ORDER BY id ASC",
                (channel_id, ig_user_id),
            ).fetchall()
        ready = []
        for row in rows:
            d = dict(row)
            nxt = d.get("next_retry_at")
            if nxt:
                try:
                    if datetime.fromisoformat(nxt) > ref:
                        continue
                except ValueError:
                    pass
            ready.append(d)
        return ready

    def summary(self, channel_id: str) -> dict[str, Any]:
        with self.connect() as con:
            counts = dict(
                con.execute(
                    "SELECT status, COUNT(*) FROM instagram_uploads WHERE channel_id = ? GROUP BY status",
                    (channel_id,),
                ).fetchall()
            )
            recent = [
                dict(r)
                for r in con.execute(
                    """
                    SELECT clip_id, status, ig_media_id, ig_permalink, last_error, published_at, updated_at
                    FROM instagram_uploads WHERE channel_id = ? ORDER BY id DESC LIMIT 10
                    """,
                    (channel_id,),
                ).fetchall()
            ]
        return {"counts": counts, "recent": recent}

    def has_active_or_pending_work(self, channel_id: str, queue_id: int | None = None, video_hash: str | None = None) -> bool:
        """Used by cleanup guards so media needed for pending IG uploads is retained."""
        if queue_id is None and not video_hash:
            return False
        with self.connect() as con:
            row = con.execute(
                """
                SELECT status FROM instagram_uploads
                WHERE channel_id = ? AND ((? IS NOT NULL AND queue_id = ?) OR (? IS NOT NULL AND video_hash = ?))
                ORDER BY id DESC LIMIT 1
                """,
                (channel_id, queue_id, queue_id, video_hash, video_hash),
            ).fetchone()
        if row is None:
            return True  # Not yet attempted for IG when IG auto-upload is active
        return row["status"] not in ("published", "skipped", "failed")


def verify_ig_video_file(video_path: str | Path, duration: float | None = None) -> Path:
    """Validate that a local video clip is safe and compliant with Instagram Reels limits."""
    path = Path(video_path)
    if path.is_symlink():
        raise ValueError("Symlink clip path is not allowed for Instagram upload.")
    if not path.is_file():
        raise FileNotFoundError(f"Clip video not found: {video_path}")
    size = path.stat().st_size
    if size < 1024:
        raise ValueError("Clip file is empty or too small for Instagram Reels.")
    if size > MAX_REEL_BYTES:
        raise ValueError("Clip exceeds Instagram 1 GiB Reels limit.")
    if path.suffix.lower() not in (".mp4", ".mov"):
        raise ValueError(f"Unsupported Instagram Reels format: {path.suffix}")
    if duration is not None and float(duration) > 0:
        dur = float(duration)
        if dur < 3.0 or dur > 900.0:
            raise ValueError(f"Instagram Reels duration must be 3s–900s (got {dur:.1f}s).")
    return path


class MetaReelsUploader:
    """Official Meta Instagram Graph API Reels uploader (resumable binary + optional HTTPS URL)."""

    def __init__(
        self,
        ig_config: dict[str, Any],
        *,
        root: Path | None = None,
        session: requests.Session | None = None,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        poll_timeout_seconds: float = DEFAULT_POLL_TIMEOUT_SECONDS,
    ):
        self.ig_config = dict(ig_config or {})
        self.root = Path(root).resolve() if root else Path.cwd().resolve()
        self.session = session or requests.Session()
        self.poll_interval = float(self.ig_config.get("poll_interval_seconds", poll_interval_seconds))
        self.poll_timeout = float(self.ig_config.get("poll_timeout_seconds", poll_timeout_seconds))

    def _creds(self, full_config: dict[str, Any]) -> dict[str, Any]:
        merged = dict(full_config or {})
        merged_ig = dict(merged.get("instagram") or {})
        for k, v in self.ig_config.items():
            if v is not None and k not in merged_ig:
                merged_ig[k] = v
        merged["instagram"] = merged_ig
        creds = read_ig_credentials(merged, root=self.root)
        if not creds["ig_user_id"] or not creds["access_token"]:
            raise InstagramError("Instagram credentials are incomplete (need ig_user_id and access_token).", auth_error=True)
        return creds

    def _init_resumable_container(
        self,
        base_url: str,
        ig_user_id: str,
        token: str,
        caption: str,
        share_to_feed: bool,
        thumb_offset_ms: int | None = None,
    ) -> tuple[str, str]:
        payload: dict[str, Any] = {
            "media_type": "REELS",
            "upload_type": "resumable",
            "caption": caption[:MAX_CAPTION_CHARS],
            "share_to_feed": "true" if share_to_feed else "false",
            "access_token": token,
        }
        if thumb_offset_ms is not None and int(thumb_offset_ms) >= 0:
            payload["thumb_offset"] = str(int(thumb_offset_ms))
        try:
            resp = self.session.post(f"{base_url}/{ig_user_id}/media", data=payload, timeout=(15, 60))
        except requests.RequestException as exc:
            raise InstagramError(
                f"Failed to initialize IG resumable container: {sanitize_graph_error(exc)}",
                retryable=True,
            ) from exc

        if resp.status_code != 200:
            code, msg = _parse_graph_error(resp)
            raise InstagramError(
                f"IG container creation rejected: {msg}",
                code=code,
                http_status=resp.status_code,
                rate_limited=(resp.status_code == 429 or code in RATE_LIMIT_CODES),
                auth_error=(resp.status_code in (401, 403) or code in AUTH_ERROR_CODES),
                retryable=(resp.status_code in RETRYABLE_HTTP_STATUSES),
            )
        data = resp.json()
        cid = str(data.get("id") or "").strip()
        if not cid:
            raise InstagramError("Meta Graph container response omitted container ID.")
        ver = base_url.rsplit("/", 1)[-1]
        uri = str(data.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{ver}/{cid}").strip()
        return cid, uri

    def _init_url_container(
        self,
        base_url: str,
        ig_user_id: str,
        token: str,
        video_url: str,
        caption: str,
        share_to_feed: bool,
    ) -> str:
        payload = {
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption[:MAX_CAPTION_CHARS],
            "share_to_feed": "true" if share_to_feed else "false",
            "access_token": token,
        }
        try:
            resp = self.session.post(f"{base_url}/{ig_user_id}/media", data=payload, timeout=(15, 60))
        except requests.RequestException as exc:
            raise InstagramError(
                f"Failed to create IG URL container: {sanitize_graph_error(exc)}",
                retryable=True,
            ) from exc
        if resp.status_code != 200:
            code, msg = _parse_graph_error(resp)
            raise InstagramError(
                f"IG URL container rejected: {msg}",
                code=code,
                http_status=resp.status_code,
                rate_limited=(resp.status_code == 429 or code in RATE_LIMIT_CODES),
                auth_error=(resp.status_code in (401, 403) or code in AUTH_ERROR_CODES),
                retryable=(resp.status_code in RETRYABLE_HTTP_STATUSES),
            )
        data = resp.json()
        cid = str(data.get("id") or "").strip()
        if not cid:
            raise InstagramError("Meta Graph container response omitted container ID.")
        return cid

    def _upload_binary(self, upload_uri: str, token: str, video_path: Path):
        file_size = video_path.stat().st_size
        headers = {
            "Authorization": f"OAuth {token}",
            "offset": "0",
            "file_size": str(file_size),
            "Content-Type": "application/octet-stream",
        }
        try:
            with video_path.open("rb") as fh:
                resp = self.session.post(upload_uri, headers=headers, data=fh, timeout=(15, 300))
        except requests.RequestException as exc:
            raise InstagramError(
                f"Video binary upload to Meta rupload failed: {sanitize_graph_error(exc)}",
                retryable=True,
            ) from exc
        if resp.status_code != 200:
            code, msg = _parse_graph_error(resp)
            raise InstagramError(
                f"Meta rupload rejected binary transfer: {msg}",
                code=code,
                http_status=resp.status_code,
                rate_limited=(resp.status_code == 429 or code in RATE_LIMIT_CODES),
                auth_error=(resp.status_code in (401, 403) or code in AUTH_ERROR_CODES),
                retryable=(resp.status_code in RETRYABLE_HTTP_STATUSES),
            )
        try:
            data = resp.json()
            if isinstance(data, dict) and data.get("success") is False:
                raise InstagramError(f"Meta rupload reported failure: {sanitize_graph_error(data)}", retryable=True)
        except ValueError:
            pass

    def _wait_container_finished(
        self,
        base_url: str,
        container_id: str,
        token: str,
        stop_event: threading.Event | None = None,
    ) -> str:
        deadline = time.monotonic() + max(10.0, self.poll_timeout)
        while True:
            if stop_event and stop_event.is_set():
                raise InstagramError("Interrupted while waiting for Instagram container processing.", retryable=True)
            try:
                resp = self.session.get(
                    f"{base_url}/{container_id}",
                    params={"fields": "status_code,status", "access_token": token},
                    timeout=(10, 30),
                )
            except requests.RequestException as exc:
                raise InstagramError(
                    f"Polling Instagram container status failed: {sanitize_graph_error(exc)}",
                    retryable=True,
                ) from exc
            if resp.status_code != 200:
                code, msg = _parse_graph_error(resp)
                raise InstagramError(
                    f"Instagram container status check failed: {msg}",
                    code=code,
                    http_status=resp.status_code,
                    rate_limited=(resp.status_code == 429 or code in RATE_LIMIT_CODES),
                    auth_error=(resp.status_code in (401, 403) or code in AUTH_ERROR_CODES),
                    retryable=(resp.status_code in RETRYABLE_HTTP_STATUSES),
                )
            data = resp.json()
            status_code = str(data.get("status_code") or "").upper()
            if status_code in ("FINISHED", "PUBLISHED"):
                return status_code
            if status_code in ("ERROR", "EXPIRED"):
                detail = data.get("status") or status_code
                raise InstagramError(f"Instagram rejected video processing ({detail}).", retryable=False)
            if time.monotonic() >= deadline:
                raise InstagramError("Timed out waiting for Instagram to finish processing the Reel.", retryable=True)
            if stop_event:
                stop_event.wait(self.poll_interval)
            else:
                time.sleep(self.poll_interval)

    def _publish_container(self, base_url: str, ig_user_id: str, container_id: str, token: str) -> str:
        """Call media_publish; treat ambiguous post-send failures safely (no blind retry)."""
        try:
            resp = self.session.post(
                f"{base_url}/{ig_user_id}/media_publish",
                data={"creation_id": container_id, "access_token": token},
                timeout=(15, 60),
            )
        except requests.Timeout as exc:
            raise InstagramError(
                f"media_publish timed out after send; verify Instagram before retrying: {sanitize_graph_error(exc)}",
                ambiguous=True,
                retryable=False,
            ) from exc
        except requests.ConnectionError as exc:
            raise InstagramError(
                f"Connection dropped during media_publish; verify Instagram before retrying: {sanitize_graph_error(exc)}",
                ambiguous=True,
                retryable=False,
            ) from exc
        except requests.RequestException as exc:
            raise InstagramError(
                f"Ambiguous media_publish failure: {sanitize_graph_error(exc)}",
                ambiguous=True,
                retryable=False,
            ) from exc

        if resp.status_code != 200:
            code, msg = _parse_graph_error(resp)
            if resp.status_code in (500, 502, 503, 504):
                raise InstagramError(
                    f"Ambiguous {resp.status_code} from media_publish: {msg}",
                    code=code,
                    http_status=resp.status_code,
                    ambiguous=True,
                    retryable=False,
                )
            raise InstagramError(
                f"Instagram media_publish refused: {msg}",
                code=code,
                http_status=resp.status_code,
                rate_limited=(resp.status_code == 429 or code in RATE_LIMIT_CODES),
                auth_error=(resp.status_code in (401, 403) or code in AUTH_ERROR_CODES),
                retryable=False,
            )

        data = resp.json()
        media_id = str(data.get("id") or "").strip()
        if not media_id:
            raise InstagramError("media_publish returned HTTP 200 without media ID.", ambiguous=True)
        return media_id

    def _fetch_permalink(self, base_url: str, ig_media_id: str, token: str) -> str:
        try:
            resp = self.session.get(
                f"{base_url}/{ig_media_id}",
                params={"fields": "id,permalink", "access_token": token},
                timeout=(10, 15),
            )
            if resp.status_code == 200:
                return str(resp.json().get("permalink") or "")
        except requests.RequestException:
            pass
        return ""

    def publish_reel(
        self,
        full_config: dict[str, Any],
        *,
        video_path: str | Path,
        caption: str,
        duration: float | None = None,
        ledger: InstagramLedger | None = None,
        ledger_row_id: int | None = None,
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Execute end-to-end local file upload -> process poll -> Reel publish."""
        path = verify_ig_video_file(video_path, duration=duration)
        creds = self._creds(full_config)
        base_url = _graph_base(creds["api_version"])
        ig_user_id = creds["ig_user_id"]
        token = creds["access_token"]
        ig_cfg = full_config.get("instagram", {})
        share_to_feed = ig_cfg.get("share_to_feed", True) is not False
        public_base = str(ig_cfg.get("public_media_base_url") or "").strip().rstrip("/")
        thumb_offset = ig_cfg.get("thumb_offset_ms")

        existing = ledger.get_row(ledger_row_id) if (ledger and ledger_row_id) else None
        container_id = str(existing.get("container_id") or "") if existing else ""
        already_uploaded_binary = bool(existing and existing.get("status") == "uploaded_binary" and container_id)

        if public_base.startswith("https://") and not already_uploaded_binary:
            video_url = f"{public_base}/{path.name}"
            container_id = self._init_url_container(base_url, ig_user_id, token, video_url, caption, share_to_feed)
            if ledger and ledger_row_id:
                ledger.save_container(ledger_row_id, container_id, video_url)
                ledger.mark_binary_uploaded(ledger_row_id)
        else:
            if not already_uploaded_binary:
                container_id, upload_uri = self._init_resumable_container(
                    base_url, ig_user_id, token, caption, share_to_feed, thumb_offset
                )
                if ledger and ledger_row_id:
                    ledger.save_container(ledger_row_id, container_id, upload_uri)
                self._upload_binary(upload_uri, token, path)
                if ledger and ledger_row_id:
                    ledger.mark_binary_uploaded(ledger_row_id)

        self._wait_container_finished(base_url, container_id, token, stop_event=stop_event)
        ig_media_id = self._publish_container(base_url, ig_user_id, container_id, token)
        permalink = self._fetch_permalink(base_url, ig_media_id, token)
        if ledger and ledger_row_id:
            ledger.mark_published(ledger_row_id, ig_media_id, permalink)
        return {
            "ig_media_id": ig_media_id,
            "container_id": container_id,
            "permalink": permalink,
            "ig_user_id": ig_user_id,
        }


def build_clean_ig_caption(config: dict[str, Any], clip: dict[str, Any], sound_profile: str | None = None) -> str:
    """Build a crisp Reels caption from rendered clip metadata or exported caption file."""
    from pipeline.instagram_export import _export_dir
    channel_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(config.get("publishing", {}).get("channel_id", "default")))
    clip_id = clip.get("clip_id") or Path(str(clip.get("video_path") or "")).stem
    cap_file = _export_dir(config, channel_id) / f"{clip_id}.caption.txt"
    if cap_file.is_file():
        try:
            text = cap_file.read_text(encoding="utf-8").strip()
            if text:
                return text[:MAX_CAPTION_CHARS]
        except OSError:
            pass
    item = dict(clip)
    raw_tags = item.get("hashtags")
    if isinstance(raw_tags, str):
        try:
            item["hashtags"] = json.loads(raw_tags)
        except Exception:
            item["hashtags"] = [t for t in raw_tags.split() if t.startswith("#")]
    if not item.get("transcript"):
        # Clean out YouTube link lines from description when transcript isn't passed on queue rows.
        desc_lines = [
            ln.strip()
            for ln in str(item.get("description") or "").splitlines()
            if ln.strip() and not ln.strip().lower().startswith("original video:")
            and not ln.strip().startswith("#")
        ]
        if desc_lines:
            item["transcript"] = desc_lines[0][:220]
    sp = sound_profile or resolve_sound_profile(config)
    return build_ig_caption(item, sp)[:MAX_CAPTION_CHARS]


class InstagramPublishingWorker:
    """Independent per-profile worker for automatic Instagram Reels scheduling."""

    def __init__(self, config: dict[str, Any], *, session: requests.Session | None = None):
        from pipeline.privacy_consent import require
        from pipeline.channel_lifecycle import resolve_config_paths
        require(config)
        self._config_root = Path.cwd().resolve()
        self.config = resolve_config_paths(self._config_root, config)
        self.publishing_config = self.config.get("publishing", {})
        self.instagram_config = self.config.get("instagram", {})
        self.channel_id = str(self.publishing_config.get("channel_id", "default"))
        db_path = self.publishing_config.get("database_path", "database/publishing_queue.db")
        from pipeline.publishing_queue import PublishingQueue
        self.queue = PublishingQueue(db_path)
        self.ledger = InstagramLedger(db_path)
        self.uploader = MetaReelsUploader(
            self.instagram_config,
            root=self._config_root,
            session=session,
        )
        default_lock = Path(db_path).resolve().parent / "instagram_worker.lock"
        self.application_lock = ApplicationLock(
            self.instagram_config.get("worker_lock", str(default_lock))
        )
        self.stop_event = threading.Event()
        self.check_interval = max(10, int(self.instagram_config.get("check_interval_seconds", 60)))
        self.max_uploads_per_day = max(1, min(25, int(self.instagram_config.get("max_uploads_per_day", 3))))
        self.upload_interval_hours = float(self.instagram_config.get("upload_interval_hours", 4))
        self.initial_retry_delay = int(self.config.get("network", {}).get("initial_delay", 30))
        self.max_retry_delay = int(self.config.get("network", {}).get("max_delay", 900))
        self._rate_limit_wait_seconds = 1800
        self._deferred: dict[int, float] = {}
        self.initialize_logging()

    def initialize_logging(self):
        log_dir = Path(self.publishing_config.get("log_directory", "logs")).resolve()
        log_dir.mkdir(parents=True, exist_ok=True)
        logger_name = f"ClipForgeInstagramWorker.{self.channel_id}.{abs(hash(str(log_dir)))}"
        self.logger = logging.getLogger(logger_name)
        self.logger.setLevel(logging.INFO)
        log_file = str((log_dir / "instagram_worker.log").resolve())
        if not any(isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", None) == log_file for h in self.logger.handlers):
            fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
            fh = logging.FileHandler(log_file, encoding="utf-8")
            fh.setFormatter(fmt)
            ch = logging.StreamHandler()
            ch.setFormatter(fmt)
            self.logger.addHandler(fh)
            self.logger.addHandler(ch)
            self.logger.propagate = False

    def request_stop(self):
        self.stop_event.set()

    def _read_live_config(self, path: Path) -> dict[str, Any]:
        import yaml
        from pipeline.channel_lifecycle import resolve_config_paths
        raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError("Invalid live configuration")
        return resolve_config_paths(self._config_root, raw)

    def _gate_ok(self) -> tuple[bool, str]:
        from pipeline.privacy_consent import allowed
        cfg = self.config
        live_path = getattr(self, "live_config_path", None)
        if live_path is not None:
            try:
                cfg = self._read_live_config(live_path)
            except Exception:
                return False, "invalid_config"
        if not allowed(cfg):
            return False, "privacy"
        ig = cfg.get("instagram", {})
        if ig.get("enabled") is not True or ig.get("auto_upload") is not True:
            return False, "disabled"
        if ig.get("pause_uploads") is True:
            return False, "paused"
        self.config = cfg
        self.instagram_config = ig
        self.max_uploads_per_day = max(1, min(25, int(ig.get("max_uploads_per_day", 3))))
        self.upload_interval_hours = float(ig.get("upload_interval_hours", 4))
        return True, "ok"

    def _resolve_clip_path(self, clip: dict[str, Any]) -> Path | None:
        raw = Path(str(clip.get("video_path") or ""))
        if raw.is_file() and not raw.is_symlink():
            return raw
        store_dir = Path(self.publishing_config.get("storage_directory", "output/publishing_store"))
        vh = clip.get("video_hash") or ""
        if vh:
            archived = store_dir / f"{vh}{raw.suffix.lower() or '.mp4'}"
            if archived.is_file() and not archived.is_symlink():
                return archived
        from pipeline.instagram_export import _export_dir
        cid = re.sub(r"[^A-Za-z0-9_-]", "_", self.channel_id)
        cid_clip = clip.get("clip_id") or raw.stem
        ready = _export_dir(self.config, cid) / f"{cid_clip}.mp4"
        if ready.is_file() and not ready.is_symlink():
            return ready
        return None

    def can_upload(self, ig_user_id: str) -> tuple[bool, str]:
        from pipeline.lifecycle import upload_budget
        return upload_budget(
            self.ledger.published_history(self.channel_id, ig_user_id),
            self.max_uploads_per_day,
            self.upload_interval_hours * 60.0,
        )

    def _evidence_ok(self, clip: dict[str, Any], resolved_path: Path) -> bool:
        from pipeline.intelligent_editing import eligible
        opts = self.config.get("editing_v12")
        if isinstance(opts, dict) and opts.get("enabled") is True:
            # Instagram scheduling runs independently of YouTube's upload gate while
            # preserving all provenance, SHA-256, layout, and local review checks.
            cfg = dict(
                self.config,
                editing_v12=dict(opts, pause_uploads=bool(self.instagram_config.get("pause_uploads", False))),
            )
        else:
            cfg = self.config
        return eligible(cfg, dict(clip, video_path=str(resolved_path)))

    def _next_candidate(self, ig_user_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        now_mono = time.monotonic()
        for row in self.ledger.pending_retry_rows(self.channel_id, ig_user_id):
            qid = row.get("queue_id")
            clip = self.queue.get_clip(qid) if qid else None
            if clip is None or clip["channel_id"] != self.channel_id:
                continue
            if clip["status"] in ("rejected", "failed"):
                continue
            resolved_path = self._resolve_clip_path(clip)
            if resolved_path is None:
                continue
            if not self._evidence_ok(clip, resolved_path):
                continue
            return clip, row

        excluded_statuses = {"rejected", "failed"}
        require_approved = self.instagram_config.get("require_approved", False) is True
        for clip in self.queue.get_clips():
            if clip["channel_id"] != self.channel_id:
                continue
            if clip["status"] in excluded_statuses:
                continue
            if require_approved and clip["status"] == "pending_review":
                continue
            qid = clip["id"]
            if now_mono < self._deferred.get(qid, 0):
                continue
            existing = self.ledger.find_by_clip(clip["video_hash"], self.channel_id, ig_user_id)
            if existing is not None:
                continue
            resolved_path = self._resolve_clip_path(clip)
            if resolved_path is None:
                self._deferred[qid] = now_mono + 900
                continue
            if not self._evidence_ok(clip, resolved_path):
                self._deferred[qid] = now_mono + 900
                continue
            return clip, None
        return None, None

    def process_once(self, execute: bool = False) -> str:
        ok, gate_reason = self._gate_ok()
        if not ok:
            return gate_reason
        if not self.application_lock.acquire():
            return "worker_busy"
        try:
            try:
                creds = self.uploader._creds(self.config)
            except InstagramError:
                return "auth_error"
            ig_user_id = creds["ig_user_id"]
            allowed_budget, reason = self.can_upload(ig_user_id)
            if not allowed_budget:
                self.logger.info("Instagram budget wait: %s", reason)
                return "cooldown"

            clip, retry_row = self._next_candidate(ig_user_id)
            if clip is None:
                return "idle"

            resolved_path = self._resolve_clip_path(clip)
            if resolved_path is None:
                return "invalid_clip"
            try:
                verify_ig_video_file(resolved_path, duration=clip.get("duration"))
            except (OSError, ValueError) as exc:
                self.logger.warning("Clip #%s rejected for IG upload: %s", clip["id"], exc)
                self._deferred[clip["id"]] = time.monotonic() + 1800
                return "invalid_clip"

            if not execute:
                self.logger.info("IG DRY RUN — would publish clip %s to @%s", clip.get("clip_id"), creds["username"] or ig_user_id)
                return "dry_run"

            caption = build_clean_ig_caption(self.config, clip)
            try:
                row = retry_row or self.ledger.begin_attempt(
                    queue_id=clip["id"],
                    channel_id=self.channel_id,
                    clip_id=clip["clip_id"],
                    video_hash=clip["video_hash"],
                    ig_user_id=ig_user_id,
                    caption=caption,
                )
                if retry_row:
                    row = self.ledger.begin_attempt(
                        queue_id=clip["id"],
                        channel_id=self.channel_id,
                        clip_id=clip["clip_id"],
                        video_hash=clip["video_hash"],
                        ig_user_id=ig_user_id,
                        caption=caption,
                    )
            except InstagramError as exc:
                self.logger.warning("IG attempt blocked: %s", exc)
                return "reconciliation_required" if exc.ambiguous else "conflict"

            try:
                result = self.uploader.publish_reel(
                    self.config,
                    video_path=resolved_path,
                    caption=caption,
                    duration=clip.get("duration"),
                    ledger=self.ledger,
                    ledger_row_id=row["id"],
                    stop_event=self.stop_event,
                )
                self.logger.info(
                    "Instagram Reel published: clip=%s media_id=%s permalink=%s",
                    clip["clip_id"],
                    result["ig_media_id"],
                    result.get("permalink") or "-",
                )
                return "published"
            except InstagramError as exc:
                self.logger.warning("Instagram upload failed for %s: %s", clip["clip_id"], exc)
                if exc.ambiguous:
                    self.ledger.mark_reconciliation_required(row["id"], str(exc))
                    return "reconciliation_required"
                if exc.rate_limited:
                    self.ledger.record_failure(
                        row["id"], str(exc), retryable=True, retry_delay_seconds=1800, clear_container=True
                    )
                    self._rate_limit_wait_seconds = 1800
                    return "rate_limited"
                if exc.auth_error:
                    self.ledger.record_failure(
                        row["id"], str(exc), retryable=True, retry_delay_seconds=600, clear_container=True
                    )
                    return "auth_error"
                state = self.ledger.record_failure(
                    row["id"],
                    str(exc),
                    retryable=exc.retryable,
                    clear_container=not bool(self.ledger.get_row(row["id"]).get("status") == "uploaded_binary"),
                )
                return state
        finally:
            self.application_lock.release()

    def run_continuously(self, execute: bool = False):
        from pipeline.process_containment import install_shutdown_handlers
        self.stop_event.clear()
        install_shutdown_handlers(on_stop=self.request_stop)
        self.logger.info("Instagram publishing worker started (channel=%s)", self.channel_id)
        retry_delay = self.initial_retry_delay
        try:
            while not self.stop_event.is_set():
                result = self.process_once(execute=execute)
                if self.stop_event.is_set():
                    break
                if result == "rate_limited":
                    self.stop_event.wait(self._rate_limit_wait_seconds)
                    continue
                if result in ("auth_error", "network_error"):
                    self.stop_event.wait(retry_delay)
                    retry_delay = min(retry_delay * 2, self.max_retry_delay)
                    continue
                retry_delay = self.initial_retry_delay
                if result == "disabled":
                    self.stop_event.wait(max(self.check_interval, 120))
                    continue
                self.stop_event.wait(self.check_interval)
        except KeyboardInterrupt:
            self.logger.info("Instagram publishing worker stopped")
