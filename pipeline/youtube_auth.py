from pathlib import Path

from google.auth.transport.requests import Request
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from pipeline.oauth_errors import AuthFailure, refresh_state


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
    # Save credentials
    # =====================================

    def save_credentials(self, credentials):

        import json
        from pipeline.token_store import save_token, TokenStorageError
        try:
            save_token(self.token_path, json.loads(credentials.to_json()))
        except (OSError, TokenStorageError, ValueError) as exc:
            raise AuthFailure('credential_storage_error') from None

        print("[AUTH] Authentication token saved")

    # =====================================
    # Authenticate
    # =====================================

    def authenticate(self, interactive=True, *, force_consent=False):

        from pipeline.token_store import encrypted, read_token, windows, TokenStorageError
        credentials = None
        legacy = False

        if force_consent and not interactive:
            raise AuthFailure('reconnect_required')

        if self.token_path.is_file() and not force_consent:

            print("[AUTH] Loading existing credentials")

            try:
                if encrypted(self.token_path):
                    credentials = Credentials.from_authorized_user_info(
                        read_token(self.token_path), self.SCOPES
                    )
                else:
                    legacy = windows()
                    credentials = Credentials.from_authorized_user_file(
                        str(self.token_path), self.SCOPES
                    )
            except (TokenStorageError, OSError):
                raise AuthFailure('credential_storage_error') from None
            except (ValueError, TypeError, KeyError):
                if not interactive:
                    raise AuthFailure('reconnect_required') from None
                credentials = None

        if (
            credentials
            and not credentials.valid
            and credentials.refresh_token
        ):

            try:

                print("[AUTH] Refreshing access token")

                credentials.refresh(Request())

                self.save_credentials(credentials)
                legacy = False

            except RefreshError as error:
                state = refresh_state(error)
                print("[AUTH] Token refresh failed: " + state)
                # Only explicit interactive consent can replace an invalid grant.
                # Do not open consent on network, quota, or client configuration failures.
                if not interactive or state != 'reconnect_required':
                    raise AuthFailure(state) from None
                credentials = None

        if not credentials or not credentials.valid:

            if not interactive:

                raise AuthFailure('reconnect_required' if self.token_path.is_file() else 'not_connected')

            if not self.client_secrets.is_file():

                raise AuthFailure('client_setup_required')

            print("[AUTH] Starting Google OAuth login")

            flow = InstalledAppFlow.from_client_secrets_file(
                str(self.client_secrets),
                self.SCOPES
            )

            credentials = flow.run_local_server(
                port=0,
                access_type="offline",
                prompt="consent select_account",
                timeout_seconds=180
            )

            self.save_credentials(credentials)
            legacy = False

        if legacy and credentials.valid:
            self.save_credentials(credentials)

        self.credentials = credentials

        print("[AUTH] Authentication successful")

        youtube = build(
            "youtube",
            "v3",
            credentials=credentials,
            cache_discovery=False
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