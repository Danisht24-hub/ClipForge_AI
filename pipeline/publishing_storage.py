import hashlib
import shutil
import tempfile

from pathlib import Path


class PublishingStorage:

    def __init__(
        self,
        storage_directory="output/publishing_store"
    ):

        self.storage_directory = Path(
            storage_directory
        ).resolve()

        self.storage_directory.mkdir(
            parents=True,
            exist_ok=True
        )

    @staticmethod
    def calculate_hash(video_path):

        sha256 = hashlib.sha256()

        with open(video_path, "rb") as file:

            for chunk in iter(
                lambda: file.read(1024 * 1024),
                b""
            ):

                sha256.update(chunk)

        return sha256.hexdigest()

    def store_video(self, video_path, expected_hash=None):

        source = Path(video_path).resolve()

        if not source.is_file():

            raise FileNotFoundError(source)

        video_hash = self.calculate_hash(source)

        if expected_hash and video_hash != expected_hash:

            raise RuntimeError(
                "Source video hash does not match "
                "the publishing queue."
            )

        destination = (
            self.storage_directory
            / f"{video_hash}{source.suffix.lower()}"
        )

        if destination.exists():

            if self.calculate_hash(destination) != video_hash:

                raise RuntimeError(
                    "Stored video failed integrity verification."
                )

            print("[STORAGE] Existing video reused")

            return destination

        with tempfile.NamedTemporaryFile(
            dir=self.storage_directory,
            suffix=".tmp",
            delete=False
        ) as temporary:

            temporary_path = Path(temporary.name)

        try:

            shutil.copy2(
                source,
                temporary_path
            )

            if self.calculate_hash(temporary_path) != video_hash:

                raise RuntimeError(
                    "Video changed during copying."
                )

            temporary_path.replace(destination)

        finally:

            if temporary_path.exists():

                temporary_path.unlink()

        print(
            f"[STORAGE] Video archived: "
            f"{destination.name}"
        )

        return destination

    def get_statistics(self):

        files = [
            path
            for path in self.storage_directory.iterdir()
            if path.is_file()
            and path.suffix.lower() == ".mp4"
        ]

        total_size = sum(
            path.stat().st_size
            for path in files
        )

        return {
            "stored_videos": len(files),
            "total_size_mb": round(
                total_size / (1024 * 1024),
                2
            )
        }
    