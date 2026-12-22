"""The wake word of Aether's voice feature: listens for "Hey Aether" while you work, hands-free.

Started by aether-core when "Listen for Hey Aether" is on (off by default) and ended with it. Cheap while
nothing is said: the microphone goes through WebRTC noise suppression and the Silero speech
detector, and only stretches of speech of under 8 seconds are transcribed (Cactus Whistle,
~0.1 s). When one starts with the wake phrase, the voice widget opens:

  "Hey Aether"                          -> voice mode, listening
  "Hey Aether, turn the volume down"    -> voice mode, already answering that
  "Hey Aether, take dictation"          -> the same widget, dictating into the app you're in

Audio stays in memory and is thrown away straight after; nothing is recorded or sent anywhere.
While voice mode is open, this pauses (voice mode has the microphone).
"""
from __future__ import annotations

import collections
import ctypes
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("CACTUS_TELEMETRY", "0")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
if os.path.isdir(os.path.expanduser("~/.cache/cactus/models/whistle")):
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402

RATE, BLOCK = 16000, 320
START_S, END_S, MAX_S = 0.2, 0.6, 8.0
# "Hey Aether" as Whistle hears it ("Hey Etha", "Hey Ether", "OK Aether", "Aether,").
WAKE = re.compile(r"^\W*(?:(?:hey|hi|ok|okay|yo)\W+)?(?:a?eth(?:a|er|ar|ir|el)|either|ether|ayther|aether)\b\W*", re.I)


def log(msg: str) -> None:
    sys.stderr.write(f"listen: {msg}\n")
    sys.stderr.flush()


def voice_open() -> bool:
    return bool(ctypes.windll.user32.FindWindowW(None, "Aether Voice"))


def studio() -> Path | None:
    for d in [HERE.parent, *HERE.parent.parents]:
        for p in (d / "aether-studio.exe", d / "target" / "release" / "aether-studio.exe"):
            if p.exists():
                return p
    return None


DICTATE = re.compile(r"^(?:start |take |begin )?(?:dictation|dictating|dictate)\b|^type (?:what|this|for me)\b", re.I)


def open_voice(request: str) -> None:
    exe = studio()
    if exe is None:
        log("aether-studio.exe not found")
        return
    if DICTATE.match(request):  # "Hey Aether, take dictation"
        args = [str(exe), "--voice", "--dictate"]
    else:
        args = [str(exe), "--voice"] + (["--ask", request] if request else [])
    subprocess.Popen(args, creationflags=0x08000000)


def main() -> None:
    import sounddevice as sd
    from openvox.audio.duplex.aec import create_echo_canceller
    from openvox.stt.audio.vad import SileroVAD
    from voice_io import Ears

    ears = Ears()
    ears.warm()
    ns = create_echo_canceller("auto", RATE, noise_suppression=True)  # WebRTC NS (no playback here, so no echo)
    vad = SileroVAD(threshold=0.6)
    q: "collections.deque[np.ndarray]" = collections.deque()
    ready = threading.Event()
    silence = np.zeros(BLOCK, np.float32)

    def on_mic(indata, frames, t, status):
        q.append(indata[:, 0].copy())
        ready.set()

    stream = None
    utter: list[np.ndarray] = []
    pre: "collections.deque[np.ndarray]" = collections.deque(maxlen=15)
    speech_run = quiet_run = 0.0
    hearing = False
    log("listening for 'Hey Aether'")
    while True:
        if voice_open():  # voice mode has the microphone
            if stream is not None:
                stream.stop()
                stream.close()
                stream = None
                q.clear()
            time.sleep(0.5)
            continue
        if stream is None:
            try:
                import mic_hub
                stream = mic_hub.input_stream(samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK, callback=on_mic)
                stream.start()
            except Exception as e:
                log(f"no microphone: {e}")
                time.sleep(5)
                continue
            vad.reset()
            utter, hearing, speech_run, quiet_run = [], False, 0.0, 0.0
        ready.wait(0.5)
        ready.clear()
        while q:
            raw = q.popleft()
            try:
                clean = np.asarray(ns.process(raw, silence[: len(raw)]), np.float32)
            except Exception:
                clean = raw
            speech = vad.is_speech(clean)
            dt = len(clean) / RATE
            if not hearing:
                pre.append(clean)
                speech_run = speech_run + dt if speech else max(0.0, speech_run - dt)
                if speech_run >= START_S:
                    hearing, utter, quiet_run = True, list(pre), 0.0
                continue
            utter.append(clean)
            quiet_run = 0.0 if speech else quiet_run + dt
            if quiet_run < END_S and len(utter) * BLOCK / RATE < MAX_S:
                continue
            audio = np.concatenate(utter)
            hearing, utter, speech_run = False, [], 0.0
            text = ears.transcribe(audio)["text"]
            m = WAKE.match(text)
            if not m:
                continue
            request = text[m.end():].strip(" ,.!?")
            log(f"wake: {request!r}")
            open_voice(request)
            time.sleep(1.0)


if __name__ == "__main__":
    main()
