"""Speaker encoder and voiceprint: python -m pytest test_speaker.py (skips without the weights)."""
import os
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import speaker  # noqa: E402

pytestmark = pytest.mark.skipif(speaker.weights_path() is None, reason="ve.safetensors not installed")
BENCH = Path(os.environ.get("LOCALAPPDATA", ".")) / "Zashiron" / "Aether" / "bench" / "hc06.wav"


def test_embedding_is_unit_length_and_deterministic():
    enc = speaker.SpeakerEncoder()
    x = (np.sin(np.arange(16000 * 2) * 0.05) * 0.3 + np.random.default_rng(0).standard_normal(32000) * 0.01).astype(np.float32)
    a, b = enc.embed(x), enc.embed(x)
    assert a.shape == (256,) and abs(np.linalg.norm(a) - 1) < 1e-5 and np.allclose(a, b)
    assert enc.embed(np.zeros(4000, np.float32)) is None  # too little speech


def test_trim_cuts_silence():
    x = np.concatenate([np.zeros(16000), np.ones(8000) * 0.5, np.zeros(16000)]).astype(np.float32)
    assert 7000 < len(speaker.trim(x)) < 10000


@pytest.mark.skipif(not BENCH.exists(), reason="benchmark recording not present")
def test_enroll_check_save_load(monkeypatch):
    monkeypatch.setattr(speaker, "STORE", Path(tempfile.mkdtemp()) / "voiceprint.json")
    with wave.open(str(BENCH)) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    clip = lambda s, d=4: a[int(s * 16000):int((s + d) * 16000)]  # noqa: E731
    vid = speaker.VoiceID.enroll([clip(s) for s in (10, 30, 60, 120, 200, 300)])
    sim, you = vid.check(clip(560, 3))
    assert you and sim > 0.8
    assert vid.check(clip(560, 0.5)) == (0.0, None)  # too short to tell
    again = speaker.VoiceID.load()
    assert again is not None and abs(again.threshold - vid.threshold) < 1e-6
    speaker.VoiceID.forget()
    assert speaker.VoiceID.load() is None
