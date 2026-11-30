import subprocess
from pathlib import Path


def extract_audio(
    video_path: str,
    output_path: str
) -> str:

    video_path = Path(video_path)
    output_path = Path(output_path)

    if not video_path.is_file():
        raise FileNotFoundError(video_path)

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    command = [
        "ffmpeg",
        "-y",
        "-i", str(video_path),
        "-vn",
        "-ac", "1",
        "-ar", "16000",
        "-c:a", "pcm_s16le",
        str(output_path)
    ]

    subprocess.run(command, check=True)

    print(f"[SUCCESS] Audio extracted: {output_path}")

    return str(output_path)