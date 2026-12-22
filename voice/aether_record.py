"""Speech recorder for testing recognition with the user's own voice (Studio > Voice).

Records the microphone exactly as voice mode receives it (16 kHz mono, no processing) and saves
each sentence as NN.wav + NN.txt, the format bench/stt_bench.py --dir reads.

stdin, one JSON object per line:
    {"op": "sentences"}                       -> {"ev": "sentences", "items": [{"text", "noise"}], "folder"}
    {"op": "start", "index": 3, "text": "…"}  -> level events while recording
    {"op": "stop"}                            -> {"ev": "saved", "index", "seconds", "peak"}
    {"op": "check"}                           -> {"ev": "checked", "quiet": {...}, "noisy": {...}, "items": [...]}
                                                 (recognition scored on what was recorded, with Whistle)
    {"op": "enroll_begin"}                    -> {"ev": "sentences", ...} six sentences for your voiceprint
    {"op": "enroll_finish"}                   -> {"ev": "enrolled", "threshold", "clips"} (voiceprint saved)
    {"op": "forget_voice"}                    -> {"ev": "forgotten"}
    {"op": "cancel"} / {"op": "quit"}
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

RATE = 16000
HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("AETHER_RECORDINGS") or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Zashiron" / "Aether" / "recordings")


def emit(ev: str, **kw) -> None:
    sys.stdout.write(json.dumps({"ev": ev, **kw}) + "\n")
    sys.stdout.flush()


def sentences() -> list[dict]:
    out = []
    for line in (HERE / "bench" / "record_sentences.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        noise = line.startswith("[noise]")
        out.append({"text": line.split("]", 1)[1].strip() if line.startswith("[") else line, "noise": noise})
    return out


class Recorder:
    def __init__(self) -> None:
        self.folder = ROOT / time.strftime("%Y-%m-%d_%H%M%S")
        self.stream = None
        self.recording = False
        self.noise = False
        self.preroll = []
        self.frames: list[np.ndarray] = []
        self.index = 0
        self.text = ""
        self.lock = threading.Lock()

    PREROLL_S = 0.4  # kept from just before you press Record, so the first word is never cut

    def open(self) -> None:
        """Open the microphone for the whole test: opening it takes most of a second."""
        if self.stream is not None:
            return
        import sounddevice as sd
        from collections import deque
        self.recording = False
        self.preroll = deque(maxlen=int(self.PREROLL_S * RATE / 480) + 1)
        last = [0.0]

        def on_mic(data, frames, t, status):
            block = data[:, 0].copy()
            with self.lock:
                (self.frames if self.recording else self.preroll).append(block)
            now = time.monotonic()
            if now - last[0] > 0.05:
                last[0] = now
                emit("level", rms=float(np.sqrt(np.mean(block ** 2))), peak=float(np.max(np.abs(block))),
                     recording=self.recording)

        import mic_hub
        self.stream = mic_hub.input_stream(samplerate=RATE, channels=1, dtype="float32", blocksize=480, callback=on_mic)
        self.stream.start()
        emit("open", device=str(sd.query_devices(kind="input")["name"]))

    def start(self, index: int, text: str, noise: bool = False) -> None:
        self.open()
        with self.lock:
            self.index, self.text, self.noise = index, text, noise
            self.frames = list(self.preroll)
            self.recording = True
        emit("recording", index=index)

    def _close(self) -> np.ndarray:
        with self.lock:
            self.recording = False
            audio = np.concatenate(self.frames) if self.frames else np.zeros(0, np.float32)
            self.frames = []
        return audio

    def shut(self) -> None:
        self._close()
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None

    def stop(self) -> None:
        audio = self._close()
        if len(audio) < RATE * 0.3:
            emit("too_short", index=self.index)
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        stem = self.folder / f"{self.index + 1:02d}{'-noise' if self.noise else ''}"
        with wave.open(str(stem.with_suffix(".wav")), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
        stem.with_suffix(".txt").write_text(self.text, encoding="utf-8")
        peak = float(np.max(np.abs(audio)))
        emit("saved", index=self.index, seconds=round(len(audio) / RATE, 2), peak=round(peak, 3),
             clipped=peak > 0.99, quiet=peak < 0.05, folder=str(self.folder))

    def cancel(self) -> None:
        self._close()


ENROLL = [
    "Hey Aether, this is my voice.",
    "I usually dictate emails and notes during the day.",
    "The quick brown fox jumps over the lazy dog.",
    "Please read the selected paragraph aloud, a little slower.",
    "My favourite number is forty two, and today is a good day.",
    "Remind me to call the office tomorrow morning at nine.",
]


def enroll(folder: Path) -> None:
    """Your voiceprint from the enrollment recordings (speaker.py), saved to Aether's data folder."""
    sys.path.insert(0, str(HERE))
    import wave as _wave
    import speaker
    clips = []
    for wav in sorted(folder.glob("*.wav")):
        with _wave.open(str(wav)) as w:
            clips.append(np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768)
    vid = speaker.VoiceID.enroll(clips)
    emit("enrolled", threshold=round(vid.threshold, 3), clips=len(clips))
    for f in folder.glob("*"):   # the voiceprint is all that's kept; the recordings aren't needed
        f.unlink()
    folder.rmdir()


def check(folder: Path) -> None:
    """Score Whistle (+ the vocabulary) on the recordings: word error rate, quiet and noisy."""
    sys.path.insert(0, str(HERE / "bench"))
    out = sys.stdout
    import stt_bench
    import voice_io
    import vocab
    sys.stdout = out
    ears = voice_io.Ears()
    ears.warm()
    items, totals = [], {}
    data = stt_bench.recordings(folder)
    for n, (cond, ref, audio) in enumerate(data):
        emit("checking", done=n, total=len(data))
        hyp = ears.transcribe(audio)["text"]  # already through the vocabulary (voice_io.fix_name)
        s, d, i = stt_bench.edit_ops(stt_bench.words(ref), stt_bench.words(hyp))
        t = totals.setdefault(cond, {"errors": 0, "words": 0, "n": 0})
        t["errors"] += s + d + i
        t["words"] += len(stt_bench.words(ref))
        t["n"] += 1
        items.append({"said": ref, "heard": hyp, "errors": s + d + i, "noisy": cond == "noisy"})
    summary = {c: {"wer": round(100 * t["errors"] / max(1, t["words"]), 1), "n": t["n"]} for c, t in totals.items()}
    emit("checked", items=items, folder=str(folder), **summary)


def main() -> None:
    rec = Recorder()
    for line in sys.stdin:
        try:
            cmd = json.loads(line)
        except ValueError:
            continue
        op = cmd.get("op")
        try:
            if op == "sentences":
                rec.folder = ROOT / time.strftime("%Y-%m-%d_%H%M%S")  # each run gets its own folder
                emit("sentences", items=sentences(), folder=str(rec.folder))
                rec.open()
            elif op == "start":
                rec.start(int(cmd.get("index", 0)), str(cmd.get("text", "")), bool(cmd.get("noise")))
            elif op == "check":
                check(rec.folder)
            elif op == "enroll_begin":
                rec.folder = ROOT.parent / "enroll-tmp" / time.strftime("%Y%m%d%H%M%S")
                emit("sentences", items=[{"text": t, "noise": False} for t in ENROLL], folder=str(rec.folder), enroll=True)
                rec.open()
            elif op == "enroll_finish":
                enroll(rec.folder)
            elif op == "forget_voice":
                sys.path.insert(0, str(HERE))
                import speaker
                speaker.VoiceID.forget()
                emit("forgotten")
            elif op == "stop":
                rec.stop()
            elif op == "cancel":
                rec.cancel()
            elif op == "quit":
                break
        except Exception as e:  # noqa: BLE001
            emit("error", text=str(e))
    rec.shut()


if __name__ == "__main__":
    main()
