"""Manual, local-only GPU inference diagnostic; no model download."""
import argparse
import time
from pathlib import Path
from faster_whisper import WhisperModel


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--audio', required=True, type=Path)
    parser.add_argument('--model', default='small')
    args = parser.parse_args()
    if not args.audio.is_file(): parser.error('Audio file not found')
    start = time.perf_counter()
    model = WhisperModel(args.model, device='cuda', compute_type='int8_float16', local_files_only=True)
    segments, info = model.transcribe(str(args.audio), beam_size=1, vad_filter=False)
    count = sum(1 for _ in segments)
    print(f'GPU inference completed: {count} segments, {time.perf_counter()-start:.2f}s, audio duration {info.duration:.2f}s')
    if count == 0: print('No speech segments; repeat with a short spoken audio recording.')

if __name__ == '__main__': main()
