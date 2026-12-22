"""Pocket TTS engine: python -m pytest test_pocket.py

The protocol tests drive PocketBackend against a tiny fake worker (no torch needed). The integration
tests start the real worker from models/pocket-venv and skip when it isn't installed. Nothing is
played: audio stays in arrays."""
import os
import sys
import textwrap
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from openvox.tts import pocket_backend as pb  # noqa: E402
from openvox.tts.kokoro_backend import voice_language  # noqa: E402

FAKE_WORKER = textwrap.dedent('''
    import base64, json, sys, threading, time
    import numpy as np
    out = sys.stdout
    def send(o):
        out.write(json.dumps(o) + "\\n"); out.flush()
    send({"ok": True, "ready": True})
    for line in sys.stdin:
        req = json.loads(line); rid = req.get("rid"); op = req.get("op")
        if op == "quit":
            break
        if op == "cancel":
            continue
        if op in ("ping", "load"):
            send({"ok": True, "rid": rid, "loaded": True, "cloning": False})
        elif op == "clone":
            send({"ok": False, "rid": rid, "error": "cloning needs access to kyutai/pocket-tts (accept the terms on Hugging Face)"})
        elif op == "say":
            if req["voice"] == "bad":
                send({"ok": False, "rid": rid, "error": "unknown Pocket voice 'bad'"}); continue
            n = 3 if len(req["text"]) > 5 else 1
            for i in range(n):
                a = (np.ones(12000, np.float32) * (i + 1) / 10).astype("<f4")
                send({"ok": True, "rid": rid, "chunk": i, "sample_rate": 24000,
                      "audio": base64.b64encode(a.tobytes()).decode()})
            send({"ok": True, "rid": rid, "done": True, "chunks": n})
''')


@pytest.fixture
def fake(tmp_path):
    script = tmp_path / "fake_worker.py"
    script.write_text(FAKE_WORKER, encoding="utf-8")
    b = pb.PocketBackend(python=sys.executable, script=script, load_timeout=30, chunk_timeout=30)
    yield b
    b.close()


def test_prefixed_voices_are_english():
    assert voice_language("pocket:alba") == "en-us"      # not 'p' -> Portuguese
    assert voice_language("custom:abc") == "en-us"
    assert voice_language("bf_emma") == "en-gb"


def test_validate(monkeypatch, tmp_path):
    monkeypatch.setattr(pb, "available", lambda: True)
    monkeypatch.setenv("OPENVOX_CUSTOM_VOICES", str(tmp_path))
    from openvox.tts.models import validate_voice
    validate_voice("pocket:alba")
    with pytest.raises(ValueError):
        validate_voice("pocket:nobody")
    with pytest.raises(ValueError):
        validate_voice("pocket:../x")
    (tmp_path / "pocket-mine.safetensors").write_bytes(b"x")
    validate_voice("pocket:mine")
    assert "pocket:mine" in pb.names() and "pocket:alba" in pb.names()
    monkeypatch.setattr(pb, "available", lambda: False)
    with pytest.raises(ValueError, match="isn't installed"):
        validate_voice("pocket:alba")
    assert pb.names() == []


def test_resolve_routes_pocket_voices(monkeypatch):
    monkeypatch.setattr(pb, "available", lambda: True)
    from openvox.tts.voices import resolve_voice
    sentinel = object()
    backend, vid = resolve_voice("pocket:alba", sentinel, "cpu")
    assert backend is pb.shared() and vid == "pocket:alba"
    pb.shutdown()


def test_protocol_stream_and_synthesize(fake):
    chunks = list(fake.stream_text("Hello there, friend.", "pocket:alba"))
    assert len(chunks) == 3 and all(c.sample_rate == 24000 for c in chunks)
    assert np.allclose(chunks[2].audio, 0.3)
    res = fake.synthesize("Hi.", "pocket:alba", 1.0)
    assert res.audio.dtype == np.float32 and len(res.audio) == 12000
    segs = list(fake.stream_segments(["One two three.", "", "Hi."], "pocket:alba", 1.0))
    assert len(segs) == 4


def test_protocol_errors_and_cancel(fake):
    with pytest.raises(pb.PocketError, match="unknown Pocket voice"):
        fake.synthesize("Hello.", "pocket:bad", 1.0)
    g = fake.stream_text("Hello there, friend.", "pocket:alba")
    next(g)
    g.close()                                   # abandons the rest; later requests unaffected
    assert len(fake.synthesize("Hello there, friend.", "pocket:alba").audio) == 36000
    with pytest.raises(pb.PocketError, match="accept the terms"):
        fake.clone(__file__, "x")
    assert fake.ping()["ok"]


def test_worker_exit_is_reported(tmp_path):
    script = tmp_path / "dies.py"
    script.write_text('import json,sys\nprint(json.dumps({"ok":True,"ready":True}),flush=True)\n'
                      'sys.stdin.readline()\n', encoding="utf-8")
    b = pb.PocketBackend(python=sys.executable, script=script, load_timeout=10, chunk_timeout=10)
    with pytest.raises(pb.PocketError, match="exited"):
        b.synthesize("Hello.", "pocket:alba")
    b.close()


# -- the real worker ---------------------------------------------------------------------------
real = pytest.mark.skipif(not pb.available(), reason="models/pocket-venv not installed")


@pytest.fixture(scope="module")
def worker(tmp_path_factory):
    env = {k: v for k, v in os.environ.items() if k not in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN")}
    env["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    env["OPENVOX_CUSTOM_VOICES"] = str(tmp_path_factory.mktemp("voices"))
    b = pb.PocketBackend(env=env)
    yield b
    b.close()


@real
def test_real_voices_and_say(worker):
    info = worker.warm()
    assert info["loaded"]
    v = worker.request({"op": "voices"})
    assert "alba" in v["voices"] and set(v["voices"]) == set(pb.PRESETS)
    chunks = list(worker.stream_text("Hello, this is a short test.", "pocket:alba"))
    audio = np.concatenate([c.audio for c in chunks])
    assert chunks[0].sample_rate == 24000
    assert 0.8 < len(audio) / 24000 < 6 and 0.01 < np.sqrt(np.mean(audio ** 2)) < 0.5


@real
def test_real_clone(worker, tmp_path):
    sr = 24000
    t = np.arange(sr * 6) / sr
    wav = tmp_path / "ref.wav"
    import wave
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((np.sin(2 * np.pi * 180 * t) * 8000).astype(np.int16).tobytes())
    if worker.ping().get("cloning"):
        name = worker.clone(wav, "test", "Test")
        assert name == "pocket:test"
        assert len(worker.synthesize("Hi there.", name).audio) > 0
    else:
        with pytest.raises(pb.PocketError, match="accept the terms"):
            worker.clone(wav, "test")


@real
def test_real_engine_stream(monkeypatch):
    from openvox.tts.engine import TTSEngine
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.setenv("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")

    class NoKokoro:
        def synthesize(self, *a, **k):
            raise AssertionError("Kokoro used for a pocket: voice")

    eng = TTSEngine(backend=NoKokoro())
    try:
        parts = list(eng.stream("It is 3:15 now. Second sentence here.", voice="pocket:alba"))
        assert parts and sum(len(p.audio) for p in parts) > 24000
        assert len(eng.synthesize("Okay.", voice="pocket:alba").audio) > 0
    finally:
        pb.shutdown()
