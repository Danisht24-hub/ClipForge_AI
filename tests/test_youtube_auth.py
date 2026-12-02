import json
import argparse

from pipeline.youtube_auth import YouTubeAuth


def main():

    parser = argparse.ArgumentParser(
        description="ClipForge AI YouTube Authentication"
    )

    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Authenticate without opening a browser"
    )

    args = parser.parse_args()

    print("=" * 65)
    print("CLIPFORGE AI — YOUTUBE AUTHENTICATION")
    print("=" * 65)

    auth = YouTubeAuth()

    youtube = auth.authenticate(
        interactive=not args.non_interactive
    )

    channel = auth.get_channel_info(youtube)

    print("\nCONNECTED YOUTUBE CHANNEL")
    print("-" * 65)

    print(
        json.dumps(
            channel,
            indent=4,
            ensure_ascii=False
        )
    )

    print("\n[SUCCESS] YouTube API connection established")


if __name__ == "__main__":

    main()