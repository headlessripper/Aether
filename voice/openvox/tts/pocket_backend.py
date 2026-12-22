"""Kyutai Pocket TTS as a second OpenVox engine (an Aether addition).

Pocket TTS needs torch, which Aether keeps out of its main environment, so it runs in its own venv
as a worker process (Aether's ``voice/pocket_worker.py``) that speaks JSON lines over stdin/stdout.
This module starts that worker on first use and keeps it (with the model and voice states) alive.

Voices are named ``pocket:<preset>`` (Kyutai's catalog, e.g. ``pocket:alba``) or ``pocket:<id>``
for a voice cloned into the voices folder as ``pocket-<id>.safetensors`` (+ ``.json``), the same
folder as custom Kokoro voices. Pocket has no speed control, so ``speed`` is ignored.

Where things are: ``OPENVOX_POCKET_PYTHON`` (the venv's python) and ``OPENVOX_POCKET_WORKER``
(the worker script); by default Aether's ``models/pocket-venv`` and ``voice/pocket_worker.py``."""
from __future__ import annotations

import base64
import itertools
import json
import os
import queue
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import numpy as np

from openvox.tts.backend import TTSBackend, TTSResult

PREFIX = "pocket:"
SAMPLE_RATE = 24000
GATED_ERROR = "cloning needs access to kyutai/pocket-tts (accept the terms on Hugging Face)"

# Kyutai's preset voices in pocket-tts 4.0.1 (pocket_tts.utils.utils._ORIGINS_OF_PREDEFINED_VOICES),
# listed here so names validate without starting the worker. The English model speaks them all
# in English; the last few were recorded for the other languages' models.
PRESETS: frozenset[str] = frozenset({
    "alba", "anna", "azelma", "bill_boerst", "caro_davy", "charles", "cosette", "daan",
    "eponine", "estelle", "eve", "fantine", "george", "giovanni", "jane", "javert", "jean",
    "juergen", "lola", "marius", "mary", "michael", "paul", "peter_yearsley", "rafael",
    "stuart_bell", "vera",
})

_AETHER_ROOT = Path(__file__).resolve().parents[3]   # voice/openvox/tts/ -> repo root


def is_pocket(name) -> bool:
    return isinstance(name, str) and name.startswith(PREFIX)


def python_exe() -> Path:
    env = os.environ.get("OPENVOX_POCKET_PYTHON")
    if env:
        return Path(env)
    venv = _AETHER_ROOT / "models" / "pocket-venv"
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def worker_script() -> Path:
    env = os.environ.get("OPENVOX_POCKET_WORKER")
    if env:
        return Path(env)
    return _AETHER_ROOT / "voice" / "pocket_worker.py"


def available() -> bool:
    """True when the Pocket venv and worker script are installed (the model may still need fetching)."""
    return python_exe().is_file() and worker_script().is_file()


def _folder() -> Path:
    from openvox.tts import custom_voices
    return custom_voices.folder()


def cloned_ids() -> list[str]:
    d = _folder()
    return sorted(p.stem[len("pocket-"):] for p in d.glob("pocket-*.safetensors")) if d.is_dir() else []


def names() -> list[str]:
    """Every Pocket voice name, or [] when Pocket isn't installed."""
    if not available():
        return []
    return sorted(PREFIX + v for v in PRESETS) + [PREFIX + v for v in cloned_ids()]


def info(name: str) -> dict:
    vid = name[len(PREFIX):] if is_pocket(name) else name
    try:
        return json.loads((_folder() / f"pocket-{vid}.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def validate(name: str) -> None:
    """Raise ValueError unless ``name`` is a usable Pocket voice."""
    vid = name[len(PREFIX):]
    if not available():
        raise ValueError(f"Voice '{name}' needs Pocket TTS, which isn't installed "
                         f"(expected {python_exe()})")
    if vid in PRESETS:
        return
    if (not vid or any(c in vid for c in "/\\:") or vid.startswith(".")
            or not (_folder() / f"pocket-{vid}.safetensors").is_file()):
        raise ValueError(f"Unknown voice '{name}'. Pocket presets: {sorted(PRESETS)}")


class PocketError(RuntimeError):
    pass


class PocketBackend(TTSBackend):
    """Talks to one long-lived Pocket worker. Thread-safe: replies are routed by request id and
    the worker runs requests one at a time, in order."""

    def __init__(self, *, python: str | os.PathLike | None = None,
                 script: str | os.PathLike | None = None, env: dict | None = None,
                 load_timeout: float = 600.0, chunk_timeout: float = 120.0) -> None:
        self._python = Path(python) if python else None
        self._script = Path(script) if script else None
        self._env = env
        self._load_timeout = load_timeout      # first reply: may include fetching the model
        self._chunk_timeout = chunk_timeout
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._queues: dict[int, queue.Queue] = {}
        self._qlock = threading.Lock()
        self._start_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._rids = itertools.count(1)
        self._loaded = False
        self._stderr_tail: list[str] = []

    def capabilities(self) -> dict:
        return {"languages": ["en-us"], "sample_rate": SAMPLE_RATE, "streaming": "chunk",
                "speed_range": (1.0, 1.0), "ssml_subset": ["break"], "cloning": True}

    # -- process ----------------------------------------------------------------------------
    def _start(self) -> None:
        with self._start_lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            py = self._python or python_exe()
            script = self._script or worker_script()
            if not py.is_file():
                raise PocketError(f"Pocket TTS isn't installed: {py} not found")
            if not script.is_file():
                raise PocketError(f"Pocket worker missing: {script}")
            env = dict(os.environ if self._env is None else self._env)
            env.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
            env.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
            env.setdefault("OPENVOX_CUSTOM_VOICES", str(_folder()))
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            self._proc = subprocess.Popen(
                [str(py), "-I", str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=env, creationflags=flags, bufsize=1,
                text=True, encoding="utf-8", errors="replace")
            self._loaded = False
            self._queues = {0: queue.Queue()}          # rid 0: messages without a rid
            proc = self._proc
            self._reader = threading.Thread(target=self._read, args=(proc,), daemon=True,
                                            name="pocket-reader")
            self._reader.start()
            threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True,
                             name="pocket-stderr").start()
            msg = self._get(0, self._load_timeout)
            if not msg.get("ready"):
                raise PocketError(f"Pocket worker didn't start: {msg}")

    def _read(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            rid = msg.get("rid") or 0
            with self._qlock:
                q = self._queues.get(rid)
            if q is not None:                 # replies to abandoned requests are dropped
                q.put(msg)
        with self._qlock:                      # the worker exited: wake every waiter
            for q in self._queues.values():
                q.put(None)

    def _drain_stderr(self, proc: subprocess.Popen) -> None:
        for line in proc.stderr:
            self._stderr_tail.append(line.rstrip())
            del self._stderr_tail[:-20]

    def _get(self, rid: int, timeout: float) -> dict:
        with self._qlock:
            q = self._queues[rid]
        try:
            msg = q.get(timeout=timeout)
        except queue.Empty:
            raise PocketError(f"Pocket worker timed out after {timeout:.0f}s") from None
        if msg is None:
            tail = "\n".join(self._stderr_tail[-5:])
            raise PocketError(f"Pocket worker exited unexpectedly. {tail}".strip())
        return msg

    def _send(self, obj: dict) -> None:
        try:
            with self._send_lock:
                self._proc.stdin.write(json.dumps(obj) + "\n")
                self._proc.stdin.flush()
        except (OSError, ValueError, AttributeError) as e:
            raise PocketError(f"Pocket worker isn't running: {e}") from None

    def _open(self, req: dict) -> int:
        self._start()
        rid = next(self._rids)
        with self._qlock:
            self._queues[rid] = queue.Queue()
        self._send({**req, "rid": rid})
        return rid

    def _close(self, rid: int) -> None:
        with self._qlock:
            self._queues.pop(rid, None)

    def _timeout(self) -> float:
        return self._chunk_timeout if self._loaded else self._load_timeout

    def request(self, req: dict) -> dict:
        """Send one single-reply request ({"op": ...}) and return its reply; raises on errors."""
        rid = self._open(req)
        try:
            msg = self._get(rid, self._load_timeout if req.get("op") in ("load", "clone")
                            else self._timeout())
        finally:
            self._close(rid)
        if not msg.get("ok"):
            raise PocketError(msg.get("error") or "Pocket worker error")
        if req.get("op") in ("load", "clone", "ping") and msg.get("loaded", True):
            self._loaded = True
        return msg

    def warm(self) -> dict:
        """Start the worker and load the model now (so the first sentence isn't slow)."""
        return self.request({"op": "load"})

    def ping(self) -> dict:
        return self.request({"op": "ping"})

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.stdin.write('{"op":"quit"}\n')
            proc.stdin.flush()
            proc.wait(timeout=10)
        except Exception:
            pass
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    # -- synthesis --------------------------------------------------------------------------
    @staticmethod
    def _voice_id(voice: str) -> str:
        return voice[len(PREFIX):] if is_pocket(voice) else voice

    def stream_text(self, text: str, voice: str) -> Iterator[TTSResult]:
        """Yield ~0.5 s chunks as the worker produces them. Closing the generator early cancels
        the rest of the generation."""
        rid = self._open({"op": "say", "text": text, "voice": self._voice_id(voice)})
        done = False
        try:
            while True:
                msg = self._get(rid, self._timeout())
                if not msg.get("ok"):
                    done = True
                    raise PocketError(msg.get("error") or "Pocket worker error")
                self._loaded = True
                if msg.get("done"):
                    done = True
                    return
                audio = np.frombuffer(base64.b64decode(msg["audio"]), dtype="<f4")
                yield TTSResult(audio=audio.astype(np.float32),
                                sample_rate=int(msg.get("sample_rate", SAMPLE_RATE)))
        finally:
            if not done:
                try:
                    self._send({"op": "cancel", "rid": rid})
                except PocketError:
                    pass
            self._close(rid)

    def synthesize(self, text: str, voice: str, speed: float = 1.0) -> TTSResult:
        parts = [r.audio for r in self.stream_text(text, voice)]
        audio = np.concatenate(parts) if parts else np.zeros(0, np.float32)
        return TTSResult(audio=np.ascontiguousarray(audio, dtype=np.float32), sample_rate=SAMPLE_RATE)

    def stream_segments(self, segments, voice: str, speed: float) -> Iterator[TTSResult]:
        for seg in segments:
            if seg and seg.strip():
                yield from self.stream_text(seg, voice)

    def get_voices(self) -> list[str]:
        return names()

    def clone(self, wav: str | os.PathLike, voice_id: str, name: str | None = None) -> str:
        """Clone a voice from a reference recording (~5 s or more of clean speech). Returns its
        voice name ("pocket:<id>"). Raises PocketError(GATED_ERROR) without access to the
        cloning weights."""
        reply = self.request({"op": "clone", "wav": os.fspath(wav), "id": voice_id,
                              "name": name or voice_id})
        return PREFIX + reply["id"]


_shared: PocketBackend | None = None
_shared_lock = threading.Lock()


def shared() -> PocketBackend:
    """The process-wide Pocket backend (one worker per process)."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = PocketBackend()
        return _shared


def shutdown() -> None:
    global _shared
    with _shared_lock:
        b, _shared = _shared, None
    if b is not None:
        b.close()
