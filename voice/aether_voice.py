"""Aether voice worker: OpenVox TTS behind a tiny binary protocol.

Started by aether-core on first use; exits by itself after --idle-seconds without work,
so an idle Aether holds no model in memory.

core -> worker (stdin, one JSON object per line):
    {"op": "speak", "id": 1, "text": "...", "voice": "af_heart", "speed": 1.0, "device": "cpu"}
    {"op": "cancel", "id": 1}
    {"op": "warm", "device": "cpu"}
    {"op": "quit"}

worker -> core (stdout, frames): u32 little-endian header length, JSON header, payload.
    {"type": "hello", "providers": [...], "voices": [...]}
    {"type": "ready", "device": "cpu", "load_ms": 900}
    {"type": "audio", "id": 1, "sr": 24000, "bytes": N}   + N bytes of float32 PCM
    {"type": "end", "id": 1, "device": "cpu", "audio_s": 4.2, "synth_s": 0.9}
    {"type": "error", "id": 1, "message": "..."}
"""
import argparse
import json
import os
import queue
import re
import struct
import sys
import threading
import time

OUT = sys.stdout.buffer
sys.stdout = sys.stderr  # stray prints from libraries go to the log, never into the protocol
_send_lock = threading.Lock()


def send(header, payload=b""):
    header = dict(header)
    header["bytes"] = len(payload)
    raw = json.dumps(header).encode("utf-8")
    with _send_lock:
        OUT.write(struct.pack("<I", len(raw)))
        OUT.write(raw)
        if payload:
            OUT.write(payload)
        OUT.flush()


def log(msg):
    sys.stderr.write(f"{msg}\n")
    sys.stderr.flush()


# ---------------------------------------------------------------- text chunking

_SENTENCE = re.compile(r"(?<=[.!?…])[\"')\]]*\s+|\n+")


def unwrap(text):
    """Join lines that were only wrapped to fit the screen or page. Text read off the screen has a
    line break at the end of every visual line; spoken as is, each line ends like a sentence, with a
    falling tone and a pause mid-sentence. Paragraph breaks, lines ending a sentence and short lines
    (headings, list items) stay separate."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out = []
    for para in re.split(r"\n\s*\n", text):
        lines = [l.strip() for l in para.split("\n") if l.strip()]
        width = max((len(l) for l in lines), default=0)  # wrapped lines run close to this
        joined = ""
        for i, line in enumerate(lines):
            if not joined:
                joined = line
                continue
            prev = joined.rsplit("\n", 1)[-1]
            ends = re.search(r"[.!?…:;][\"')\]]*$", prev)
            bullet = re.compile(r"^(?:[-•*·▪●◦]|\d{1,3}[.)])\s")
            listed = bullet.match(line) or bullet.match(prev)
            short = len(prev) < 0.6 * width and not prev.endswith(",")  # a heading, or a line that ended
            if re.search(r"[A-Za-z]-$", prev) and re.match(r"[a-z]", line) and not listed:
                joined = joined[:-1] + line           # "exam-" + "ple" -> "example"
            elif ends or listed or short:
                joined += "\n" + line
            else:
                joined += " " + line
        if joined:
            out.append(joined)
    return "\n\n".join(out)


def chunks_for_speech(text, first_max=40, second_max=120, max_chars=280):
    """Split into sentence-sized chunks, growing in size. Measured on this engine, latency is
    about 0.14 s + 13 ms per character, so a ~40-character first chunk is heard in about half
    a second; while it plays, the next (longer) chunk is synthesised, and so on."""
    parts = [p.strip() for p in _SENTENCE.split(unwrap(text)) if p and p.strip()]
    out = []
    for p in parts:
        while len(p) > max_chars:
            cut = _soft_cut(p, max_chars)
            out.append(p[:cut].strip())
            p = p[cut:].strip()
        if p:
            out.append(p)
    # The first chunks are kept short so speech starts sooner, but a cut is a pause: cut at a comma
    # (where a speaker pauses anyway), and mid-phrase only when the sentence is long enough that
    # waiting for all of it would be worse.
    for index, limit in ((0, first_max), (1, second_max)):
        if len(out) > index and len(out[index]) > limit:
            head = out[index]
            cut = _comma_cut(head, int(limit * 1.75), min_len=limit // 2)
            if cut is None and len(head) > limit * 2.5:
                cut = _soft_cut(head, limit, min_len=limit // 2)
            if cut:
                out[index:index + 1] = [head[:cut].strip(), head[cut:].strip()]
    return [c for c in out if c]


def _comma_cut(s, limit, min_len=20):
    """Last comma/semicolon/colon/dash at or before `limit`, or None."""
    window = s[:limit]
    best = max(window.rfind(m) for m in (";", ":", ",", " –", " -"))
    return best + 1 if best >= min_len and best < len(s) - 8 else None


def _soft_cut(s, limit, min_len=40):
    """Best place to cut `s` at or before `limit`: after a comma/semicolon/colon, else a space."""
    window = s[:limit]
    for mark in (";", ":", ",", " –", " -"):
        i = window.rfind(mark)
        if i >= min_len:
            return i + 1
    i = window.rfind(" ")
    return i if i >= min_len // 2 else limit


# ---------------------------------------------------------------- barge-in

class BargeIn:
    """Stops reading when the user talks over it, with OpenVox's own pieces: the duplex
    coordinator (echo cancellation, with a warm-up guard that mutes the mic while it learns
    the room) and Silero VAD.

    The core plays the audio, so it reports how far playback has got ("played"); we feed
    exactly that audio to the canceller as the far-end reference. The microphone is open only
    while Aether is speaking with this feature on, and closes 1.5 s after reports stop."""

    RATE = 16000
    BLOCK = 320            # 20 ms
    SPEECH_S = 0.35        # this much voice in a row interrupts
    QUIET_CLOSE_S = 1.5

    def __init__(self):
        self.coordinator = None
        self.vad = None
        self.stream = None
        self.rid = None
        self.ref24 = []        # this request's audio at 24 kHz, in chunks
        self.ref_total = 0
        self.ref_pushed = 0    # samples (24 kHz) already given to the canceller
        self.last_report = 0.0
        self.speech_run = 0.0
        self.fired = False
        self.echo_floor = 0.002   # running level of what is left of Aether's own voice
        self.lock = threading.Lock()

    def begin(self, rid):
        with self.lock:
            self.rid = rid
            self.ref24 = []
            self.ref_total = 0
            self.ref_pushed = 0
            self.speech_run = 0.0
            self.fired = False
            self.echo_floor = 0.002
            if self.coordinator is not None:
                self.coordinator.reference.clear()

    def add_audio(self, rid, audio, sr):
        with self.lock:
            if rid == self.rid:
                if sr != 24000:
                    import numpy as np
                    n = int(len(audio) * 24000 / sr)
                    audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype("float32")
                self.ref24.append(audio)
                self.ref_total += len(audio)

    def played(self, rid, seconds):
        import numpy as np
        with self.lock:
            if rid != self.rid or self.fired:
                return
            self.last_report = time.monotonic()
            target = min(int(seconds * 24000), self.ref_total)
            if target > self.ref_pushed:
                chunk = self._slice(self.ref_pushed, target)
                self.ref_pushed = target
                n16 = int(len(chunk) * self.RATE / 24000)
                if n16 > 0:
                    ref = np.interp(np.linspace(0, len(chunk) - 1, n16), np.arange(len(chunk)), chunk).astype("float32")
                    self._ensure_open()
                    self.coordinator.reference.push(ref)
        self._ensure_open()

    def _slice(self, a, b):
        import numpy as np
        out, pos = [], 0
        for c in self.ref24:
            lo, hi = max(a - pos, 0), min(b - pos, len(c))
            if lo < hi:
                out.append(c[lo:hi])
            pos += len(c)
            if pos >= b:
                break
        return np.concatenate(out) if out else np.zeros(0, "float32")

    def cancel(self, rid):
        with self.lock:
            if rid == self.rid:
                self.rid = None
        self._close()

    def _ensure_open(self):
        if self.stream is not None:
            return
        import sounddevice as sd
        from openvox.audio.duplex.coordinator import DuplexCoordinator
        from openvox.stt.audio.vad import SileroVAD

        if self.coordinator is None:
            # Kept for the worker's lifetime, so the canceller remembers the room.
            self.coordinator = DuplexCoordinator(self.RATE, backend="auto", warmup_s=2.0)
            self.vad = SileroVAD(threshold=0.6)
            log(f"barge-in ready (echo canceller: {self.coordinator.aec.name})")
        self.vad.reset()
        import mic_hub
        self.stream = mic_hub.input_stream(samplerate=self.RATE, channels=1, dtype="float32",
                                           blocksize=self.BLOCK, callback=self._on_mic)
        self.stream.start()
        threading.Thread(target=self._close_when_quiet, daemon=True).start()

    def _on_mic(self, indata, frames, t, status):
        from openvox.audio.types import AudioFormat, AudioFrame
        if self.fired or self.rid is None:
            return
        import numpy as np
        frame = AudioFrame(indata[:, 0].copy(), AudioFormat(self.RATE), t_start=0.0, seq=0)
        clean = self.coordinator.process(frame).samples
        level = float(np.sqrt(np.mean(clean * clean))) if len(clean) else 0.0
        speech = self.vad.is_speech(clean)
        # Double-talk guard: a person talking over Aether is much louder than the echo the
        # canceller leaves behind. Learn that residue while nobody speaks, and only count
        # speech that stands well above it (about +12 dB).
        if not speech:
            self.echo_floor = 0.95 * self.echo_floor + 0.05 * level
        loud_enough = level > max(4.0 * self.echo_floor, 0.008)
        if speech and loud_enough:
            self.speech_run += frames / self.RATE
        else:
            self.speech_run = max(0.0, self.speech_run - frames / self.RATE * 0.5)
        if self.speech_run >= self.SPEECH_S:
            self.fired = True
            send({"type": "barge", "id": self.rid})

    def _close_when_quiet(self):
        while self.stream is not None:
            time.sleep(0.25)
            if self.rid is None or self.fired or time.monotonic() - self.last_report > self.QUIET_CLOSE_S:
                self._close()
                return

    def _close(self):
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------- engines

_engines = {}


def engine(device):
    if device not in _engines:
        from openvox.tts import TTSEngine

        # Only one device's model in memory at a time.
        _engines.clear()
        t = time.perf_counter()
        eng = TTSEngine(device="cuda" if device == "gpu" else "cpu")
        _engines[device] = eng
        send({"type": "ready", "device": device, "load_ms": int((time.perf_counter() - t) * 1000)})
    return _engines[device]


# ---------------------------------------------------------------- main loop

class Worker:
    def __init__(self, idle_seconds):
        self.idle_seconds = idle_seconds
        self.jobs = queue.Queue()
        self.cancelled = set()
        self.busy = False
        self.last_activity = time.monotonic()
        self.barge = BargeIn()

    def hello(self):
        providers, voices = [], []
        try:
            import onnxruntime as ort

            providers = ort.get_available_providers()
        except Exception as e:  # noqa: BLE001
            log(f"onnxruntime unavailable: {e}")
        try:
            from openvox.tts.models import voices as list_voices

            voices = list(list_voices())
        except Exception as e:  # noqa: BLE001
            log(f"voice list unavailable: {e}")
        send({"type": "hello", "providers": providers, "voices": voices, "pid": os.getpid()})

    def read_stdin(self):
        """Reads commands without ever leaving a read pending on the pipe.

        On Windows, a thread blocked in ReadFile on stdin stops other threads from loading
        DLLs (the C runtime of a new DLL checks the standard handles during start-up), which
        deadlocks the first `import numpy` or the GPU runtime. So we ask the pipe how many
        bytes are waiting (PeekNamedPipe) and read only those."""
        import ctypes
        import msvcrt
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        peek = k32.PeekNamedPipe
        peek.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                         ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        peek.restype = wintypes.BOOL
        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
        fd = sys.stdin.fileno()
        pending = b""
        while True:
            avail = wintypes.DWORD(0)
            if not peek(handle, None, 0, None, ctypes.byref(avail), None):
                os._exit(0)  # the core closed the pipe: it is gone
            if not avail.value:
                time.sleep(0.02 if self.busy else 0.05)
                continue
            pending += os.read(fd, avail.value)
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                self.handle_line(line.decode("utf-8", "replace").strip())

    def handle_line(self, line):
        if not line:
            return
        try:
            msg = json.loads(line)
        except ValueError:
            return
        op = msg.get("op")
        self.last_activity = time.monotonic()
        if op == "cancel":
            self.cancelled.add(msg.get("id"))
            self.barge.cancel(msg.get("id"))
        elif op == "played":
            try:
                self.barge.played(msg.get("id"), float(msg.get("s", 0.0)))
            except Exception as e:  # noqa: BLE001  (no microphone, etc.: reading goes on)
                log(f"barge-in unavailable: {e!r}")
        elif op in ("speak", "warm"):
            self.jobs.put(msg)
        elif op == "quit":
            os._exit(0)

    def watchdog(self):
        while True:
            time.sleep(5)
            if not self.busy and self.jobs.empty() and time.monotonic() - self.last_activity > self.idle_seconds:
                log("idle: exiting to free memory")
                os._exit(0)

    def run(self):
        # Load every native library before any thread starts (see read_stdin).
        import numpy  # noqa: F401
        import kokoro_onnx  # noqa: F401
        import openvox.tts  # noqa: F401

        self.hello()
        threading.Thread(target=self.read_stdin, daemon=True).start()
        threading.Thread(target=self.watchdog, daemon=True).start()
        while True:
            msg = self.jobs.get()
            self.busy = True
            try:
                if msg["op"] == "warm":
                    eng = engine(msg.get("device", "cpu"))
                    for _ in eng.stream("Ready.", speed=1.0):
                        pass
                else:
                    self.speak(msg)
            except Exception as e:  # noqa: BLE001
                log(f"error: {e!r}")
                send({"type": "error", "id": msg.get("id", 0), "message": str(e)})
            finally:
                self.busy = False
                self.last_activity = time.monotonic()

    def speak(self, msg):
        rid = msg["id"]
        if rid in self.cancelled:
            return
        device = msg.get("device", "cpu")
        eng = engine(device)
        voice = msg.get("voice") or None
        speed = float(msg.get("speed", 1.0))
        barge = bool(msg.get("barge"))
        if barge:
            self.barge.begin(rid)
        audio_s = 0.0
        synth_s = 0.0
        for chunk in chunks_for_speech(msg["text"]):
            if rid in self.cancelled:
                break
            t = time.perf_counter()
            for res in eng.stream(chunk, voice=voice, speed=speed):
                synth_s += time.perf_counter() - t
                if rid in self.cancelled:
                    break
                if barge:
                    self.barge.add_audio(rid, res.audio, int(res.sample_rate))
                pcm = res.audio.astype("<f4", copy=False).tobytes()
                audio_s += len(res.audio) / float(res.sample_rate)
                send({"type": "audio", "id": rid, "sr": int(res.sample_rate), "device": device}, pcm)
                t = time.perf_counter()
        send({"type": "end", "id": rid, "device": device, "audio_s": audio_s, "synth_s": synth_s})
        self.cancelled.discard(rid)


def selftest(text):
    """Time the first audio and the real-time factor without the core: python aether_voice.py --selftest"""
    for device in ("cpu",):
        t0 = time.perf_counter()
        eng = engine(device)
        t1 = time.perf_counter()
        first = None
        audio = 0.0
        for chunk in chunks_for_speech(text):
            for res in eng.stream(chunk):
                if first is None:
                    first = time.perf_counter() - t1
                audio += len(res.audio) / res.sample_rate
        total = time.perf_counter() - t1
        log(f"{device}: load {t1 - t0:.2f}s, first audio {first:.2f}s, "
            f"{audio:.1f}s of audio in {total:.2f}s (rtf {total / max(audio, 1e-6):.2f})")


def main():
    try:  # the GPU build of onnxruntime goes first when the optional GPU voice is installed
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import voice_io
        if voice_io.gpu_runtime():
            log("GPU voice runtime found")
    except Exception as e:  # noqa: BLE001
        log(f"GPU voice runtime not used: {e}")
    ap = argparse.ArgumentParser()
    ap.add_argument("--idle-seconds", type=float, default=300)
    ap.add_argument("--selftest", nargs="?", const="Aether reads anything on your screen. "
                    "This is a quick test of how fast the first words arrive, and how long a longer "
                    "paragraph takes to synthesise on this machine.")
    args = ap.parse_args()
    if args.selftest:
        OUT.write(b"")  # keep stdout clean
        selftest(args.selftest)
        return
    Worker(args.idle_seconds).run()


if __name__ == "__main__":
    main()
