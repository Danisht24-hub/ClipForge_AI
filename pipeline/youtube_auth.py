from contextlib import contextmanager
from pathlib import Path
import threading
import time

from google.auth.transport.requests import Request
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from pipeline.oauth_errors import AuthFailure, GrantUnavailable, confirmed_grant_loss, refresh_state
from pipeline.token_store import acquire_token_lock, inprocess_token_mutex


class YouTubeAuth:

    SCOPES = [
        "https://www.googleapis.com/auth/youtube.upload",
        "https://www.googleapis.com/auth/youtube.readonly"
    ]

    def __init__(
        self,
        client_secrets="credentials/client_secrets.json",
        token_path="credentials/token.json"
    ):

        self.client_secrets = Path(client_secrets)
        self.token_path = Path(token_path)

        self.credentials = None

    # =====================================
    # Synchronized token helpers
    # =====================================

    @staticmethod
    def _token_identity(obj):
        import hashlib, json
        refresh = obj.get("refresh_token")
        payload = [obj.get("client_id"), refresh] if refresh else obj
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    @staticmethod
    def _token_lock_path(token_path):
        return Path(str(token_path) + ".lock")

    # =====================================
    # Save credentials
    # =====================================

    def save_credentials(self, credentials):
        self._persist_refreshed_credentials(credentials)

    def _persist_refreshed_credentials(
        self,
        credentials,
        *,
        expected_identity=None,
        loaded_access_token=None,
        require_existing=False,
        before_save=None,
        nonblocking_lock=False,
    ):
        import json
        from pipeline.token_store import read_token, save_token, TokenStorageError
        obj = json.loads(credentials.to_json())
        try:
            if before_save is not None and not before_save():
                raise AuthFailure("changed")
            if require_existing and (not self.token_path.parent.is_dir() or not self.token_path.is_file()):
                raise AuthFailure("not_connected")
            with inprocess_token_mutex(self.token_path), acquire_token_lock(self.token_path, nonblocking=nonblocking_lock):
                if before_save is not None and not before_save():
                    raise AuthFailure("changed")
                if require_existing and (not self.token_path.parent.is_dir() or not self.token_path.is_file()):
                    raise AuthFailure("not_connected")
                if expected_identity is not None and self.token_path.is_file():
                    current_obj = read_token(self.token_path)
                    current_identity = self._token_identity(current_obj)
                    if current_identity != expected_identity:
                        # Grant replaced, reconnected, or swapped concurrently: never overwrite newer grant.
                        raise AuthFailure("changed")
                    if loaded_access_token and current_obj.get("token") not in (None, loaded_access_token):
                        current_creds = Credentials.from_authorized_user_info(current_obj, self.SCOPES)
                        if current_creds.valid:
                            return current_creds
                save_token(self.token_path, obj)
                print("[AUTH] Authentication token saved")
                return credentials
        except AuthFailure:
            raise
        except (OSError, TokenStorageError, ValueError):
            raise AuthFailure("credential_storage_error") from None

    # =====================================
    # Authenticate
    # =====================================

    def authenticate(
        self,
        interactive=True,
        *,
        force_consent=False,
        force_refresh=False,
        nonblocking_lock=False,
        require_existing_on_refresh=False,
        before_save=None,
    ):
        import json
        from pipeline.token_store import encrypted, read_token, windows, TokenStorageError
        credentials = None
        legacy = False
        loaded_identity = None
        loaded_access_token = None

        if force_refresh and interactive:
            raise ValueError("Forced grant recheck must be noninteractive")
        if force_consent and not interactive:
            raise AuthFailure("reconnect_required")

        def _load_locked():
            nonlocal credentials, legacy, loaded_identity, loaded_access_token
            credentials = None
            legacy = False
            loaded_identity = None
            loaded_access_token = None
            if self.token_path.is_file() and not force_consent:
                print("[AUTH] Loading existing credentials")
                try:
                    if encrypted(self.token_path):
                        raw_obj = read_token(self.token_path)
                        credentials = Credentials.from_authorized_user_info(raw_obj, self.SCOPES)
                    else:
                        legacy = windows()
                        credentials = Credentials.from_authorized_user_file(
                            str(self.token_path), self.SCOPES
                        )
                        try:
                            raw_obj = json.loads(self.token_path.read_text(encoding="utf-8-sig"))
                            if not isinstance(raw_obj, dict):
                                raw_obj = {}
                        except (ValueError, OSError):
                            cid = getattr(credentials, "client_id", None)
                            rtok = getattr(credentials, "refresh_token", None)
                            atok = getattr(credentials, "token", None)
                            raw_obj = {
                                "client_id": cid if isinstance(cid, str) else None,
                                "refresh_token": rtok if isinstance(rtok, str) else None,
                                "token": atok if isinstance(atok, str) else None,
                            }
                    if force_refresh and raw_obj.get("token_uri") not in (
                        "https://oauth2.googleapis.com/token", "https://accounts.google.com/o/oauth2/token"
                    ):
                        raise AuthFailure("oauth_config_error")
                    loaded_identity = self._token_identity(raw_obj)
                    loaded_access_token = raw_obj.get("token")
                except (TokenStorageError, OSError):
                    raise AuthFailure("credential_storage_error") from None
                except (ValueError, TypeError, KeyError):
                    if not interactive:
                        raise AuthFailure("reconnect_required") from None
                    credentials = None

        with inprocess_token_mutex(self.token_path):
            try:
                with acquire_token_lock(self.token_path, nonblocking=nonblocking_lock):
                    _load_locked()
            except AuthFailure:
                raise
            except OSError:
                raise AuthFailure("credential_storage_error") from None

            if (
                credentials
                and (force_refresh or not credentials.valid)
                and credentials.refresh_token
            ):
                try:
                    print("[AUTH] Refreshing access token")
                    credentials.refresh(Request())
                    if type(self).save_credentials is not YouTubeAuth.save_credentials:
                        # Subclasses such as DeferredAuth stage credentials in memory until account match.
                        self.save_credentials(credentials)
                    elif interactive:
                        self._persist_refreshed_credentials(
                            credentials,
                            expected_identity=loaded_identity,
                            loaded_access_token=loaded_access_token,
                        )
                    else:
                        updated = self._persist_refreshed_credentials(
                            credentials,
                            expected_identity=loaded_identity,
                            loaded_access_token=loaded_access_token,
                            require_existing=True if require_existing_on_refresh or not interactive else False,
                            before_save=before_save,
                            nonblocking_lock=nonblocking_lock,
                        )
                        if updated is not None:
                            credentials = updated
                    legacy = False
                except RefreshError as error:
                    state = refresh_state(error)
                    print("[AUTH] Token refresh failed: " + state)
                    if not interactive and confirmed_grant_loss(error):
                        raise GrantUnavailable() from None
                    if not interactive or state != "reconnect_required":
                        raise AuthFailure(state) from None
                    credentials = None

        if force_refresh and (not credentials or not credentials.refresh_token):
            raise AuthFailure("reconnect_required")
        if not credentials or not credentials.valid:
            if not interactive:
                raise AuthFailure("reconnect_required" if self.token_path.is_file() else "not_connected")
            if not self.client_secrets.is_file():
                raise AuthFailure("client_setup_required")
            print("[AUTH] Starting Google OAuth login")
            flow = InstalledAppFlow.from_client_secrets_file(
                str(self.client_secrets),
                self.SCOPES,
            )
            credentials = flow.run_local_server(
                port=0,
                access_type="offline",
                prompt="consent select_account",
                timeout_seconds=180,
            )
            self.save_credentials(credentials)
            legacy = False

        if legacy and credentials.valid:
            if type(self).save_credentials is not YouTubeAuth.save_credentials:
                self.save_credentials(credentials)
            else:
                self._persist_refreshed_credentials(
                    credentials,
                    expected_identity=loaded_identity,
                    loaded_access_token=loaded_access_token,
                    require_existing=True,
                    before_save=before_save,
                )

        self.credentials = credentials
        print("[AUTH] Authentication successful")
        youtube = build(
            "youtube",
            "v3",
            credentials=credentials,
            cache_discovery=False,
        )
        return youtube

    # =====================================
    # Connected channel information
    # =====================================

    @staticmethod
    def get_channel_info(youtube):

        response = youtube.channels().list(
            part="snippet,statistics",
            mine=True
        ).execute()

        items = response.get("items", [])

        if not items:

            raise AuthFailure('no_channel')

        channel = items[0]

        snippet = channel["snippet"]

        statistics = channel.get("statistics", {})

        return {

            "channel_id": channel["id"],

            "title": snippet["title"],

            "description": snippet.get(
                "description", ""
            ),

            "custom_url": snippet.get(
                "customUrl"
            ),

            "created_at": snippet.get(
                "publishedAt"
            ),

            "subscribers": statistics.get(
                "subscriberCount"
            ),

            "video_count": statistics.get(
                "videoCount"
            ),

            "view_count": statistics.get(
                "viewCount"
            )

        }