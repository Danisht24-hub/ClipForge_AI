import time
import hashlib
import socket
import httplib2

from pathlib import Path
from urllib.parse import urlparse

from googleapiclient.http import MediaFileUpload
from googleapiclient.errors import HttpError

from pipeline.youtube_auth import YouTubeAuth
from pipeline.oauth_errors import AuthFailure


def _extract_api_error_info(content):
    """Extract a short, sanitized Google API error reason/message without secrets."""
    import json
    import re
    try:
        if isinstance(content, (bytes, bytearray)):
            text = content.decode("utf-8", "replace")
        elif isinstance(content, str):
            text = content
        else:
            return None, None
        data = json.loads(text)
        err = data.get("error") if isinstance(data, dict) else None
        if not isinstance(err, dict):
            return None, None
        errors = err.get("errors") if isinstance(err.get("errors"), list) else []
        reason = None
        for item in errors:
            if isinstance(item, dict) and isinstance(item.get("reason"), str) and item["reason"].strip():
                reason = re.sub(r"[^A-Za-z0-9_.-]", "", item["reason"].strip())[:64]
                break
        raw_msg = err.get("message") if isinstance(err.get("message"), str) else ""
        msg = re.sub(r"\s+", " ", raw_msg).strip()[:160] if raw_msg else None
        return reason, msg
    except Exception:
        return None, None


class UploadPrestartError(RuntimeError):
    """Error raised strictly before any upload data could reach or create a remote video."""

    _clipforge_proven_not_started = True


class UploadSessionRejectedError(UploadPrestartError):
    """Resumable upload initiation returned an explicit 4xx client rejection."""

    def __init__(self, status, message="Could not establish resumable upload session.", reason=None):
        super().__init__(message)
        self.status = int(status)
        self.reason = reason


class UploadRateLimitError(UploadPrestartError):
    """Resumable upload initiation returned explicit HTTP 429 rate limiting."""

    def __init__(self, status=429, message="Upload session initiation rate-limited (HTTP 429).", retry_after=None):
        super().__init__(message)
        self.status = int(status)
        self.retry_after = retry_after


class UploadSessionAmbiguousError(RuntimeError):
    """Upload initiation outcome is ambiguous (5xx/gateway/timeout/missing Location); require reconciliation."""

    _clipforge_proven_not_started = False

    def __init__(self, status=None, message="Ambiguous resumable upload session initiation response."):
        super().__init__(message)
        self.status = int(status) if status is not None else None


class YouTubeUploader:

    CATEGORY_MAP = {
        "general": "22",
        "gaming": "20",
        "podcast": "22",
        "educational": "27",
        "interview": "22",
        "comedy": "23",
        "motivation": "22",
        "irl": "22"
    }

    RETRYABLE_ERRORS = {
        429, 500, 502, 503, 504
    }

    def __init__(self, config):

        self.config = config

        self.auth = YouTubeAuth(
            client_secrets=config.get(
                "client_secrets",
                "credentials/client_secrets.json"
            ),
            token_path=config.get(
                "token_path",
                "credentials/token.json"
            )
        )

        self.youtube = None
        self.channel = None

        self.chunk_size = (
            config.get("chunk_size_mb", 8)
            * 1024 * 1024
        )

        self.max_retries = config.get(
            "max_retries", 3
        )

    # =====================================
    # Connect to YouTube
    # =====================================

    def connect(self):

        # Do not retain a stale or wrong-channel client after a failed check.
        old = self.youtube
        self.youtube = self.channel = None
        if old is not None and hasattr(old, 'close'):
            old.close()
        api = self.auth.authenticate(interactive=False)
        try:
            channel = self.auth.get_channel_info(api)
            expected = self.config.get('expected_channel_id')
            if expected and expected != channel['channel_id']:
                raise AuthFailure('mismatch')
        except Exception:
            if hasattr(api, 'close'): api.close()
            raise
        self.youtube, self.channel = api, channel

        print(
            f"[YOUTUBE] Connected to: "
            f"{self.channel['title']}"
        )

        return self.channel

    # =====================================
    # File integrity verification
    # =====================================

    @staticmethod
    def calculate_hash(video_path):

        sha256 = hashlib.sha256()

        with open(video_path, "rb") as file:

            while True:

                chunk = file.read(1024 * 1024)

                if not chunk:
                    break

                sha256.update(chunk)

        return sha256.hexdigest()

    def verify_file(self, clip):

        video_path = Path(
            clip["video_path"]
        ).resolve()

        if not video_path.is_file():

            raise FileNotFoundError(video_path)

        expected_hash = clip.get("video_hash")

        if expected_hash:

            actual_hash = self.calculate_hash(
                video_path
            )

            if actual_hash != expected_hash:

                raise RuntimeError(
                    "Video file has changed since "
                    "it was registered in the queue."
                )

        return video_path

    # =====================================
    # Prepare metadata
    # =====================================

    def prepare_metadata(self, clip):

        title = clip["title"].strip()[:100]

        if not title:
            raise ValueError("Video title is empty")

        description = (
            clip.get("description") or ""
        )

        hashtags = clip.get("hashtags") or []
        search_tags = list(clip.get("search_tags") or [])
        if len(search_tags) < 8:
            try:
                from pipeline.metadata_generator import MetadataGenerator
                extracted = MetadataGenerator.extract_search_keywords(
                    title,
                    description,
                    category=clip.get("category", "general"),
                    source_credit=clip.get("source_credit"),
                    max_keywords=20,
                )
                search_tags.extend(extracted)
            except Exception:
                pass

        tags = []
        seen_tags = set()

        for raw_tag in [*hashtags, *search_tags]:

            tag = str(raw_tag or "").lstrip("#").strip()

            if tag and tag.lower() not in seen_tags and len(tag) <= 60:

                candidate = tags + [tag]

                if len(",".join(candidate)) <= 450:

                    tags.append(tag)
                    seen_tags.add(tag.lower())

        category = clip.get(
            "category", "general"
        )

        category_id = self.CATEGORY_MAP.get(
            category,
            self.config.get("category_id", "22")
        )

        made_for_kids = self.config.get(
            "made_for_kids"
        )

        if not isinstance(made_for_kids, bool):

            raise ValueError(
                "Configure made_for_kids explicitly "
                "before uploading."
            )

        status = {"privacyStatus": ("public" if self.config.get("_authorized_upload_privacy") == "public" else "private"), "selfDeclaredMadeForKids": made_for_kids}
        if clip.get("_publish_at"):
            from pipeline.lifecycle import utc
            if not self.config.get("_authorized_schedule") or status["privacyStatus"] != "private":
                raise ValueError("Scheduled publishing is not authorized.")
            status["publishAt"] = utc(clip["_publish_at"]).isoformat().replace("+00:00", "Z")

        snippet = {
            "title": title,
            "description": description[:5000],
            "tags": tags,
            "categoryId": category_id,
        }
        lang = clip.get("language") or self.config.get("language")
        if lang in ("en", "hi"):
            snippet["defaultLanguage"] = lang
            snippet["defaultAudioLanguage"] = lang

        return {

            "snippet": snippet,

            "status": status

        }

    # =====================================
    # Upload video
    # =====================================

    def upload(
        self,
        clip,
        recovery_manager=None,
        recovery_state=None,
        authorization_check=None
    ):

        def _mark_prestart(exc):
            try:
                setattr(exc, "_clipforge_proven_not_started", True)
            except (AttributeError, TypeError):
                pass

        try:
            if self.youtube is None:
                self.connect()

            video_path = self.verify_file(clip)

            body = self.prepare_metadata(clip)

            if recovery_state and recovery_state.get("privacy_status", "private") != body["status"]["privacyStatus"]:
                raise RuntimeError("Upload privacy changed; reconcile the existing attempt first.")

            if recovery_state and recovery_state.get("publish_at") != clip.get("_publish_at"):
                raise RuntimeError("Scheduled publication changed; reconcile existing attempt.")
            if clip.get("_publish_at"):
                from datetime import datetime, timezone, timedelta
                from pipeline.lifecycle import utc
                if utc(clip["_publish_at"]) <= datetime.now(timezone.utc)+timedelta(minutes=1):
                    raise RuntimeError("Scheduled publication time is too close or already past.")
            queue_id = clip.get("id")

            if recovery_manager is not None and queue_id is None:
                raise ValueError("Queue ID is required for persistent recovery.")

            media = MediaFileUpload(
                str(video_path),
                mimetype="video/mp4",
                chunksize=self.chunk_size,
                resumable=True
            )

            request = self.youtube.videos().insert(
                part="snippet,status",
                body=body,
                media_body=media,
                notifySubscribers=False
            )
        except Exception as exc:
            _mark_prestart(exc)
            raise

        def check_authorization():
            if authorization_check is not None:
                authorization_check()

        def validate_session(uri):
            parsed = urlparse(uri)
            host = parsed.hostname or ""
            if (parsed.scheme != "https" or parsed.username or parsed.password
                    or parsed.port not in (None, 443)
                    or not (host == "googleapis.com" or host.endswith(".googleapis.com"))):
                raise RuntimeError("Unexpected upload session endpoint.")

        # Restore an existing resumable upload session.

        if recovery_state and recovery_state.get("session_uri"):

            try:
                validate_session(recovery_state["session_uri"])
            except Exception as exc:
                _mark_prestart(exc)
                raise
            request.resumable_uri = recovery_state["session_uri"]

            request.resumable_progress = (
                recovery_state.get("uploaded_bytes", 0)
            )

            # Force a server-side progress check before
            # sending more video data.

            request._in_error_state = True

            print("[RECOVERY] Restoring existing upload session.")

        response = None
        retries = 0

        start_time = time.perf_counter()

        def persist_progress():

            if recovery_manager is None:
                return

            session_uri = getattr(
                request,
                "resumable_uri",
                None
            )

            if not session_uri:
                return

            validate_session(session_uri)
            uploaded_bytes = int(
                getattr(
                    request,
                    "resumable_progress",
                    0
                )
            )

            saved = recovery_manager.save_progress(
                queue_id,
                session_uri,
                uploaded_bytes
            )

            if not saved:
                raise RuntimeError(
                    "Unable to persist upload session."
                )

        print("=" * 65)
        print("YOUTUBE VIDEO UPLOAD")
        print("=" * 65)

        print(f"Title: {body['snippet']['title']}")
        print(f"File: {video_path.name}")
        print("Privacy:", body["status"]["privacyStatus"])

        # Open and persist the session separately, before next_chunk can send media.
        if recovery_manager is not None and not request.resumable_uri:
            try:
                check_authorization()
                headers = dict(request.headers)
                headers.update({
                    "X-Upload-Content-Type": media.mimetype(),
                    "X-Upload-Content-Length": str(media.size()),
                    "content-length": str(request.body_size),
                })
            except Exception as exc:
                _mark_prestart(exc)
                raise
            try:
                resp, _content = request.http.request(
                    request.uri, method=request.method, body=request.body, headers=headers
                )
            except (httplib2.error.ServerNotFoundError, socket.gaierror, ConnectionRefusedError) as exc:
                # Connect failed before reaching any HTTP handler; no remote video possible.
                _mark_prestart(exc)
                raise
            except Exception as exc:
                # Lost response, reset after send, TLS drop, or timeout during Step 1 POST:
                # remote session creation cannot be disproved; require reconciliation.
                recovery_manager.require_reconciliation(
                    queue_id,
                    f"Upload session initialization response lost ({type(exc).__name__})."
                )
                raise

            status = int(resp.status)
            if status == 429:
                raw_retry = resp.get("retry-after") if hasattr(resp, "get") else None
                retry_after = int(raw_retry) if isinstance(raw_retry, str) and raw_retry.strip().isdigit() else None
                raise UploadRateLimitError(429, retry_after=retry_after)
            if 400 <= status < 500 and status != 408:
                reason, detail = _extract_api_error_info(_content)
                parts = [f"HTTP {status}"]
                if reason:
                    parts.append(reason)
                if detail:
                    parts.append(detail)
                raise UploadSessionRejectedError(
                    status,
                    f"Upload session initiation rejected ({': '.join(parts)}).",
                    reason=reason,
                )
            if status != 200:
                # Temporary server / gateway / unexpected status (408, 500, 502, 503, 504, 3xx, 2xx!=200):
                # upstream could have processed the request despite error status; reconcile safely.
                recovery_manager.require_reconciliation(
                    queue_id,
                    f"Ambiguous upload session initiation status (HTTP {status})."
                )
                raise UploadSessionAmbiguousError(
                    status,
                    f"Ambiguous resumable upload session initiation status (HTTP {status})."
                )
            location = resp.get("location") if hasattr(resp, "get") else None
            if not location:
                recovery_manager.require_reconciliation(
                    queue_id,
                    "Upload session response (HTTP 200) omitted Location header."
                )
                raise UploadSessionAmbiguousError(200, "Could not establish resumable upload session (missing Location header).")
            try:
                validate_session(location)
            except Exception:
                recovery_manager.require_reconciliation(
                    queue_id,
                    "Upload session response returned invalid Location header."
                )
                raise UploadSessionAmbiguousError(200, "Unexpected upload session endpoint.") from None
            request.resumable_uri = location
            persist_progress()

        while response is None:

            try:

                check_authorization()
                progress, response = request.next_chunk(
                    num_retries=0
                )

                if response is None:
                    persist_progress()

                retries = 0

                if progress:

                    percentage = int(
                        progress.progress() * 100
                    )

                    print(
                        f"[UPLOAD] {percentage}% completed"
                    )

            except HttpError as error:

                persist_progress()

                status = error.resp.status

                # An expired or missing session must not
                # automatically trigger a fresh upload.

                if status in {404, 410}:

                    if recovery_manager is not None:

                        recovery_manager.require_reconciliation(
                            queue_id,
                            "Resumable upload session unavailable."
                        )

                    raise

                if (
                    status not in self.RETRYABLE_ERRORS
                    or retries >= self.max_retries
                ):

                    raise

                if not getattr(request, "resumable_uri", None):
                    raise
                request._in_error_state = True
                retries += 1

                delay = min(
                    60,
                    2 ** retries
                )

                print(
                    f"[RETRY] HTTP {status}. "
                    f"Retrying in {delay}s"
                )

                time.sleep(delay)

            except BaseException:

                persist_progress()

                raise

        video_id = response.get("id")

        if not video_id:

            raise RuntimeError(
                "YouTube returned no video ID."
            )

        elapsed = round(
            time.perf_counter() - start_time,
            2
        )

        result = {
            "youtube_video_id": video_id,

            "youtube_url": (
                f"https://www.youtube.com/watch?v={video_id}"
            ),

            "privacy_status": response.get(
                "status", {}
            ).get(
                "privacyStatus", "unknown"
            ),

            "publish_at": response.get("status", {}).get("publishAt"),
            "upload_time": elapsed,

            "channel_id": self.channel["channel_id"]
        }

        # Commit the successful upload before returning
        # control to the publishing worker.

        if recovery_manager is not None:

            saved = recovery_manager.mark_completed(
                queue_id,
                video_id,
                observed_privacy=result['privacy_status']
            )

            if not saved:

                raise RuntimeError(
                    "Upload completion could not be persisted."
                )

        print("\n[SUCCESS] Video uploaded")

        print(f"Video ID: {video_id}")
        print(f"URL: {result['youtube_url']}")
        print(f"Upload time: {elapsed}s")

        return result