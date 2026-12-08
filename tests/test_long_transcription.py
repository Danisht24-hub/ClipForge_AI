"""Offline regression: real WAV reads, mocked Whisper, no network/model download."""
import importlib.util
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS, ModuleType
import numpy as np
import soundfile as sf

# Isolate the fake dependency; don't replace production modules on disk.
root = Path(__file__).resolve().parents[1]
model_module = ModuleType('faster_whisper')
model_module.WhisperModel = object
original = sys.modules.get('faster_whisper')
sys.modules['faster_whisper'] = model_module
try:
    spec = importlib.util.spec_from_file_location('transcription_under_test', root/'pipeline'/'transcription.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
finally:
    if original is None:
        del sys.modules['faster_whisper']
    else:
        sys.modules['faster_whisper'] = original

class Model:
    def __init__(self): self.calls = []
    def transcribe(self, audio, **kwargs):
        n = len(audio) if isinstance(audio, np.ndarray) else sf.info(str(audio)).frames
        self.calls.append((isinstance(audio, np.ndarray), n, kwargs))
        duration = n / 16000
        # Silent first long chunk tests progress & delayed language selection.
        if isinstance(audio, np.ndarray) and len(self.calls) == 1:
            return iter([]), NS(language='en', duration=duration)
        word = NS(word=' hello ', start=.1, end=.3, probability=.9)
        return iter([NS(start=.1, end=.4, text=' hello ', words=[word])]), NS(language='hi', duration=duration)


def main():
    t = module.Transcriber.__new__(module.Transcriber)
    t.language = None; t.model = Model(); t.CHUNK_SECONDS = 2
    with tempfile.TemporaryDirectory() as tmp:
        audio = Path(tmp)/'long.wav'
        sf.write(audio, np.zeros(16000*5, dtype=np.float32), 16000)
        out = t.transcribe(audio)
        assert [n for _, n, _ in t.model.calls] == [32000, 32000, 16000]
        assert all(is_array for is_array, _, _ in t.model.calls)
        assert [kw['language'] for _, _, kw in t.model.calls] == [None, None, 'hi']
        assert out['language'] == 'hi' and out['duration'] == 5
        assert [s['start'] for s in out['segments']] == [2.1, 4.1]
        assert [s['words'][0]['end'] for s in out['segments']] == [2.3, 4.3]
        assert all(kw['vad_filter'] and kw['word_timestamps'] for _, _, kw in t.model.calls)
        t.model = Model(); t.language = 'en'
        short = Path(tmp)/'short.wav'
        sf.write(short, np.zeros(16000, dtype=np.float32), 16000)
        out = t.transcribe(short)
        assert len(t.model.calls) == 1 and not t.model.calls[0][0]
        assert out['duration'] == 1 and out['segments'][0]['start'] == .1
        # Stereo WAV downmix and final short chunk.
        stereo = Path(tmp)/'stereo.wav'
        sf.write(stereo, np.zeros((16000*5, 2), dtype=np.float32), 16000)
        chunks = list(t._audio_chunks(stereo))
        assert [offset for offset, _ in chunks] == [0., 2., 4.]
        assert all(x.ndim == 1 and x.dtype == np.float32 for _, x in chunks)
    print('PASS: bounded reads, silence, language, global word timestamps, tail, stereo and short-file compatibility')

if __name__ == '__main__': main()
