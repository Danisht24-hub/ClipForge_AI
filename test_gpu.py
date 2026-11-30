import time
import ctranslate2

from faster_whisper import WhisperModel
from pathlib import Path

VIDEO_PATH = Path("data/raw/speed_test.mp4")

if not VIDEO_PATH.is_file():
    raise FileNotFoundError(
        f"Input video not found: {VIDEO_PATH.resolve()}"
    )

print("=" * 60)
print("CLIPFORGE AI — GPU TRANSCRIPTION TEST")
print("=" * 60)

print(
    "CUDA devices:",
    ctranslate2.get_cuda_device_count()
)

start_time = time.perf_counter()

print("\nLoading Whisper Small on GPU...")

model = WhisperModel(
    "small",
    device="cuda",
    compute_type="int8_float16",
    download_root="models"
)

print("Model loaded successfully.")

print("\nStarting transcription...")

segments, info = model.transcribe(
    str(VIDEO_PATH),
    language="en",
    beam_size=5,
    word_timestamps=True,
    vad_filter=True
)

word_count = 0

for segment in segments:

    print(
        f"[{segment.start:.2f}s - "
        f"{segment.end:.2f}s] "
        f"{segment.text}"
    )

    word_count += len(segment.words or [])

elapsed = time.perf_counter() - start_time

print("\n" + "=" * 60)
print("GPU TRANSCRIPTION COMPLETED")
print("=" * 60)

print(f"Audio duration: {info.duration:.2f}s")
print(f"Total processing time: {elapsed:.2f}s")
print(f"Words detected: {word_count}")

print(
    f"Overall processing speed: "
    f"{info.duration / elapsed:.2f}x real time"
)