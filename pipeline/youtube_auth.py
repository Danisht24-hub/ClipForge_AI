from pathlib import Path

from google.auth.transport.requests import Request
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build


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

            credentials = Credentials.from_authorized_user_file(
                str(self.token_path),
                self.SCOPES
            )

        if (
            credentials
            and not credentials.valid
            and credentials.refresh_token
        ):

            try:

                print("[AUTH] Refreshing access token")

                credentials.refresh(Request())

                self.save_credentials(credentials)

            except RefreshError:

                print("[AUTH] Token refresh failed")

                credentials = None

        if not credentials or not credentials.valid:

            if not interactive:

                raise RuntimeError(
                    "YouTube authorization required. "
                    "Run test_youtube_auth.py first."
                )

            if not self.client_secrets.is_file():

                raise FileNotFoundError(
                    self.client_secrets
                )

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

            raise RuntimeError(
                "No YouTube channel found "
                "for the authorized account"
            )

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