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

        self.token_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        temporary_path = self.token_path.with_suffix(".tmp")

        temporary_path.write_text(
            credentials.to_json(),
            encoding="utf-8"
        )

        temporary_path.replace(self.token_path)

        print("[AUTH] Authentication token saved")

    # =====================================
    # Authenticate
    # =====================================

    def authenticate(self, interactive=True):

        credentials = None

        if self.token_path.is_file():

            print("[AUTH] Loading existing credentials")

            try:
                credentials = Credentials.from_authorized_user_file(
                    str(self.token_path), self.SCOPES
                )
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

                raise AuthFailure('oauth_config_error')

            print("[AUTH] Starting Google OAuth login")

            flow = InstalledAppFlow.from_client_secrets_file(
                str(self.client_secrets),
                self.SCOPES
            )

            credentials = flow.run_local_server(
                port=0,
                access_type="offline",
                prompt="consent"
            )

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