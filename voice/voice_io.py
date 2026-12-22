"""The assistant's ears and mouth, for voice mode and Listen mode.

Ears: Cactus Whistle (16 MB, ~0.08 s for 5 s of speech on this CPU), loaded on first use and
sharing the Cactus runtime with Needle. Mouth: OpenVox (Kokoro), on the CPU or GPU the core's
arbiter picks, streamed sentence by sentence so the first words play within about half a second.

Nothing is recorded to disk; audio lives in memory only while it's being transcribed.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
RATE = 16000

# Whistle hears the name "Aether" as these; it's the one word every user says to it.
_NAME = re.compile(r"\b(?:a?eth(?:a|er|ar|ir)|either|ether|ayther|ather|ethel)\b", re.I)


def fix_name(text: str) -> str:
    """Names and terms the recogniser gets wrong ("Hey Etha" -> "Hey Aether", "open box" -> "OpenVox"),
    corrected with care (vocab.py); the old start-of-sentence rule is the fallback."""
    try:
        import vocab
        return vocab.fix(text)
    except Exception:
        pass
    text = re.sub(r"^((?:hey|hi|ok|okay|yo)[ ,]+)" + _NAME.pattern, lambda m: m.group(1) + "Aether", text, flags=re.I)
    return re.sub(r"^" + _NAME.pattern + r"(?=[,.!? ])", "Aether", text, flags=re.I)


def gpu_dir() -> Path | None:
    """The optional GPU voice runtime (onnxruntime-gpu + the cuDNN parts Kokoro needs), from setup_models."""
    try:
        sys.path.insert(0, str(HERE))
        from setup_models import models_dir
        d = models_dir() / "voice-gpu"
        return d if (d / ".ready").exists() else None
    except Exception:
        return None


_gpu_set_up = False


def gpu_runtime() -> bool:
    """Puts the GPU build of onnxruntime first, before anything imports onnxruntime. It runs on the
    CPU just as well, so once it's there it's always used and the arbiter picks the device."""
    global _gpu_set_up
    d = gpu_dir()
    if d is None:
        return False
    if not _gpu_set_up:
        _gpu_set_up = True
        if "onnxruntime" in sys.modules and "voice-gpu" not in (sys.modules["onnxruntime"].__file__ or ""):
            return False  # the CPU build is already loaded in this process
        cuda = d.parent / "llama.cpp-cuda"  # CUDA runtime and cuBLAS, shared with the assistant's model
        for dll_dir in (d / "cudnn", cuda):
            if dll_dir.is_dir():
                os.add_dll_directory(str(dll_dir))
                os.environ["PATH"] = str(dll_dir) + os.pathsep + os.environ.get("PATH", "")
        sys.path.insert(0, str(d))
    return True


def settings() -> dict:
    try:
        return json.loads((Path(os.environ["APPDATA"]) / "Zashiron/Aether/settings.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def pcm16_to_float(b64: str, rate: int = RATE) -> np.ndarray:
    pcm = np.frombuffer(base64.b64decode(b64), dtype="<i2").astype(np.float32) / 32768.0
    if rate != RATE and len(pcm):
        n = int(len(pcm) * RATE / rate)
        pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)
    return pcm


class SecondPass:
    """A more accurate recogniser (Whisper distil-large-v3 on an NVIDIA GPU) that rechecks dictated
    text after Whistle has typed it. On a 15-minute technical video it got the domain words Whistle
    missed ("serial port", not "cereal port"); it takes ~3 s per utterance on a T1200, so it corrects
    in place rather than making you wait. Off when there's no CUDA GPU or the model isn't downloaded."""

    MODEL = "distil-large-v3"

    def __init__(self):
        self._m = None
        self._failed = False
        self._lock = threading.Lock()

    @staticmethod
    def available() -> bool:
        try:
            import ctranslate2
            from faster_whisper.utils import download_model
            if ctranslate2.get_cuda_device_count() < 1:
                return False
            download_model(SecondPass.MODEL, local_files_only=True)
            return True
        except Exception:
            return False

    def transcribe(self, audio: np.ndarray) -> str:
        with self._lock:
            if self._failed:
                return ""
            if self._m is None:
                try:
                    from faster_whisper import WhisperModel
                    self._m = WhisperModel(self.MODEL, device="cuda", compute_type="int8_float16", local_files_only=True)
                except Exception:
                    self._failed = True
                    return ""
            segs, _ = self._m.transcribe(audio, language="en", beam_size=1, condition_on_previous_text=False, vad_filter=False)
            return fix_name(" ".join(x.text.strip() for x in segs).strip())

    def unload(self) -> None:
        with self._lock:
            self._m = None


class Ears:
    def __init__(self):
        self._w = None
        self._lock = threading.Lock()

    def _model(self):
        if self._w is None:
            from cactus.agent import whistle
            self._w = whistle.Whistle()
        return self._w

    def warm(self) -> None:
        with self._lock:
            self._model()

    def transcribe(self, audio: np.ndarray) -> dict:
        """{"text", "ms"}; empty text for silence, coughs and noise."""
        t = time.perf_counter()
        if len(audio) < RATE * 0.25:
            return {"text": "", "ms": 0}
        with self._lock:
            r = self._model().transcribe(audio, language="en")
        text = fix_name((r.get("text") or "").strip())
        if re.fullmatch(r"[\s.,!?\-…]*|\(.*\)|\[.*\]", text):  # "(silence)", "[music]", punctuation
            text = ""
        return {"text": text, "ms": round((time.perf_counter() - t) * 1000)}


def speakable(md: str) -> str:
    """Markdown and file-system noise out, so it reads naturally."""
    t = re.sub(r"```.*?```", " ", md or "", flags=re.S)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "a link", t)
    t = re.sub(r"(\*\*|__|\*|`|#+ )", "", t)
    t = re.sub(r"[A-Za-z]:[\\/](?:[^\\/\s]+[\\/])+([^\\/\s]+)", r"\1", t)  # C:/a/b/file.pdf -> file.pdf
    return re.sub(r"\s+", " ", t).strip()


def _wav_b64(audio: np.ndarray, sr: int) -> str:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return base64.b64encode(buf.getvalue()).decode()


class _Speaker:
    """Plays the mouth's audio on the default output when no voice window is open to play it."""

    def __init__(self):
        import queue
        self.q: "queue.Queue" = queue.Queue()
        self.gen = 0
        threading.Thread(target=self._run, daemon=True).start()

    def play(self, gen: int, audio: np.ndarray, sr: int) -> None:
        self.q.put((gen, audio, sr))

    def stop(self) -> None:
        self.gen += 1  # anything queued from before is dropped; the current chunk stops within ~50 ms
        import sounddevice as sd
        try:
            sd.stop()
        except Exception:
            pass

    def _run(self) -> None:
        import sounddevice as sd
        while True:
            gen, audio, sr = self.q.get()
            if gen != self.gen:
                continue
            try:
                with sd.OutputStream(samplerate=sr, channels=1, dtype="float32", blocksize=1024) as out:
                    for i in range(0, len(audio), sr // 20):
                        if gen != self.gen:
                            break
                        out.write(np.ascontiguousarray(audio[i:i + sr // 20], np.float32).reshape(-1, 1))
            except Exception:
                pass


class Mouth:
    """Speaks: into voice mode's window when it's open (sink), else straight to the speakers. One reply at a
    time; a new one or stop() ends the old. Events: ("speaking", id, on)."""

    def __init__(self, emit, choose_device=None, record=None):
        self.emit = emit
        self.choose_device = choose_device or (lambda: "cpu")
        self.record = record or (lambda device, cost: None)
        self._engines: dict[str, object] = {}
        self._current = None
        self._lock = threading.Lock()
        self.sink = None  # (sid, float32 audio, sample rate) -> None: voice mode plays it natively

    def _engine(self, device: str):
        if device not in self._engines:
            from openvox.tts import TTSEngine
            self._engines.clear()  # one device's model in memory at a time
            self._engines[device] = TTSEngine(device="cuda" if device == "gpu" else "cpu")
        return self._engines[device]

    def warm(self) -> None:
        try:
            eng = self._engine(self.choose_device())
            for _ in eng.stream("Ready.", speed=1.0):
                pass
        except Exception:
            pass

    def speak(self, sid: str, text: str, voice: str = "", speed: float = 0.0) -> None:
        self.stop()
        if self.sink is None and getattr(self, "_speaker", None) is None:
            self._speaker = _Speaker()
        stop = threading.Event()
        with self._lock:
            self._current = (sid, stop)
        threading.Thread(target=self._run, args=(sid, speakable(text), voice, speed, stop), daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            if self._current:
                self._current[1].set()
                self.emit("speaking", id=self._current[0], on=False)
                self._current = None
        if getattr(self, "_speaker", None) is not None:
            self._speaker.stop()

    def _run(self, sid, text, voice, speed, stop) -> None:
        sys.path.insert(0, str(HERE))
        out = sys.stdout
        from aether_voice import chunks_for_speech  # (that module points stdout at stderr for its own protocol)
        sys.stdout = out
        s = settings()
        voice = voice or s.get("voice") or "af_heart"
        speed = float(speed or s.get("speed") or 1.0)
        seq = 0
        try:
            device = self.choose_device()
            eng = self._engine(device)
            audio_s = synth_s = 0.0
            for chunk in chunks_for_speech(text):
                if stop.is_set():
                    break
                t = time.perf_counter()
                parts = [r for r in eng.stream(chunk, voice=voice, speed=speed)]
                synth_s += time.perf_counter() - t
                if stop.is_set() or not parts:
                    break
                audio = np.concatenate([np.asarray(p.audio, dtype=np.float32).reshape(-1) for p in parts])
                sr = int(parts[0].sample_rate)
                audio_s += len(audio) / sr
                if seq == 0:
                    self.emit("speaking", id=sid, on=True)
                if self.sink is not None:
                    self.sink(sid, audio, sr)
                else:
                    self._speaker.play(self._speaker.gen, audio, sr)
                seq += 1
            if audio_s > 1:
                self.record(device, synth_s / audio_s)
        except Exception as e:
            self.emit("speaking", id=sid, on=False, error=str(e))
            return
        if not stop.is_set():
            self.emit("speaking", id=sid, on=False, synthesized=True)
