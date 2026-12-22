"""Voice mode's audio, done natively so it can be done properly.

A web view can't cancel the echo of audio it didn't play through a call, and its noise
suppression only takes off steady hiss. Here the assistant owns both ends:

  microphone (16 kHz) -> WebRTC AEC3 echo canceller, fed the exact samples being played
                      -> WebRTC noise suppression and automatic gain (same module)
                      -> Silero speech detector (voices, not noise)
                      -> utterances -> Cactus Whistle -> the assistant
  the assistant's reply -> OpenVox voice -> speaker, and the same samples into the canceller

So Aether doesn't hear itself, keyboard clatter and fans don't start an utterance, and talking
over Aether stops it (barge-in), with a double-talk guard against what the canceller leaves.

One voice mode. Each thing you say goes where it's meant (Router below): typed into the app
you're writing in, or answered by Aether out loud. A thin outline marks the window your words
would be typed into. Spoken fixes: "no, that was for you" (unsays the typing and asks it),
"type that" (types what Aether just heard), "new line", "delete that".
"Hey Aether" (aether_listen.py, when on) only opens this same widget.

Events (to Studio's voice widget): vstate {phase, target, editable, went, heard, saying, muted, error, aec},
level {low, high, rms}.
"""
from __future__ import annotations

import collections
import json
import os
import ctypes
import re
import threading
import time

import numpy as np
from pathlib import Path

RATE = 16000
BLOCK = 320                 # 20 ms
START_S = 0.16              # this much speech starts an utterance
END_S = 0.8                 # this much quiet ends it
MIN_S = 0.35                # shorter is a cough, not words
RAW_WHEN_QUIET = False       # measured: noise suppression doesn't hurt Whistle (8.3% vs 9.4% raw WER), so keep it
BARGE_S = 0.3               # this much speech over Aether's voice interrupts it
CAPTION_S = 0.7             # live captions this often while you talk
LEVEL_HZ = 15               # orb updates


def bands(x: np.ndarray) -> dict:
    """Low (lowest third), high (top half) and overall level, 0..1, mapped like a browser's AnalyserNode
    (-100..-30 dB), so the orb moves as it does in Herzian Code."""
    if len(x) < 64:
        return {"low": 0.0, "high": 0.0, "rms": 0.0}
    seg = x[-512:] * np.hanning(min(512, len(x)))
    mag = np.abs(np.fft.rfft(seg))[1:65] / len(seg)
    db = 20 * np.log10(mag + 1e-9)
    v = np.clip((db + 100) / 70, 0, 1)
    n = len(v)
    return {"low": float(v[: max(1, n // 3)].mean()), "high": float(v[n // 2:].mean()),
            "rms": float(min(1.0, np.sqrt(np.mean(x * x)) * 6))}


def _resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst or not len(x):
        return x.astype(np.float32)
    n = int(round(len(x) * dst / src))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


class Player:
    """Plays the reply and hands every sample, as it goes out, to the echo canceller."""

    def __init__(self, coordinator):
        self.coord = coordinator
        self.q: collections.deque = collections.deque()
        self.lock = threading.Lock()
        self.stream = None
        self.sr = 0
        self.last = np.zeros(1, np.float32)
        self.done_at = 0.0

    def _open(self, sr: int):
        import sounddevice as sd
        if self.stream is not None and self.sr == sr:
            return
        self.close()
        self.sr = sr
        self.stream = sd.OutputStream(samplerate=sr, channels=1, dtype="float32", blocksize=sr // 50,
                                      callback=self._fill)
        self.stream.start()

    def play(self, audio: np.ndarray, sr: int) -> None:
        with self.lock:
            self._open(sr)
            self.q.append(np.asarray(audio, np.float32).reshape(-1))

    def _fill(self, out, frames, t, status):
        buf = np.zeros(frames, np.float32)
        got = 0
        with self.lock:
            while got < frames and self.q:
                head = self.q[0]
                take = min(frames - got, len(head))
                buf[got:got + take] = head[:take]
                got += take
                if take == len(head):
                    self.q.popleft()
                else:
                    self.q[0] = head[take:]
        out[:, 0] = buf
        if got:
            self.done_at = time.monotonic() + 0.25
            self.coord.reference.push(_resample(buf, self.sr, RATE))
        self.last = buf

    @property
    def busy(self) -> bool:
        return bool(self.q) or time.monotonic() < self.done_at

    def stop(self) -> None:
        with self.lock:
            self.q.clear()
        self.done_at = 0.0
        self.coord.reference.clear()  # or the canceller "removes" echo that never comes, injecting it

    def close(self) -> None:
        s, self.stream = self.stream, None
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception:
                pass


# ---- what you say, and where it goes
WAKE = re.compile(r"^\W*(?:(?:hey|hi|ok|okay|yo)\W+)?aether\b\W*", re.I)
TYPE_IT = re.compile(r"^\W*(?:type|write|put|insert|dictate)(?:\s+(?:this|that|out|down|in))?\s*[:,]\s*(.+)$", re.I)
TYPE_LAST = re.compile(r"^\W*(?:type|write|put) (?:that|it)(?: (?:down|in|there|in there))?\W*$", re.I)
WAS_FOR_YOU = re.compile(r"^\W*(?:no\W+)?(?:that was|that's|it was|i was talking) (?:for|to) you\W*$|^\W*(?:don't|do not) type that\W*$", re.I)
NEW_LINE = re.compile(r"\b(?:new line|next line)\b[.,!?]?", re.I)
NEW_PARA = re.compile(r"\b(?:new paragraph)\b[.,!?]?", re.I)
UNDO = re.compile(r"^\W*(?:delete that|scratch that|undo that|remove that)\W*$", re.I)
EDIT_ONLY = re.compile(r"^\W*(?:new line|next line|new paragraph)\W*$", re.I)
# Said to Aether, not text: questions to it, and commands for the PC.
FOR_AETHER = re.compile(
    r"^\W*(?:"
    r"(?:what|who|when|where|why|how|which)(?:'s|\s)|"
    r"(?:can|could|would|will|do|does|did|is|are|should) (?:you|i|my|it|this|that|there)\b|"
    r"(?:tell|explain|summari[sz]e|calculate|search|find|look up|check|show|translate|define|remind|read)\b|"
    r"(?:open|launch|start|close|quit|switch to) \w|"
    r"(?:set|change|turn|adjust|mute|unmute|increase|decrease|lower|raise)\b.{0,25}\b(?:volume|brightness|sound|screen|theme|dark|light|wi-?fi|bluetooth)\b|"
    r"(?:lock|restart|shut ?down|sleep)\b.{0,12}\b(?:pc|computer|screen|laptop)\b|"
    r"(?:next|previous|play|pause|resume|stop|skip)\b.{0,10}\b(?:track|song|music|media|video|reading|talking)\b|"
    r"(?:stop|be quiet|shush|never ?mind|cancel)\W*$"
    r")", re.I)
MOMENTUM_S = 25.0           # what you were just doing (typing or talking) carries on this long
ARMED_S = 90.0              # dictation stays on this long after the last typed words
START_DICTATION = re.compile(r"^\W*(?:(?:start|begin|take)\s+)?(?:dictation|dictating)\W*$|^\W*(?:start|begin) typing\W*$|^\W*type for me\W*$", re.I)
STOP_DICTATION = re.compile(r"^\W*(?:stop|end|finish|quit|cancel)\s+(?:dictation|dictating|typing)\W*$", re.I)


class Router:
    """Decides, for each thing said, whether it's text to type or something for Aether.

    1. Explicit beats everything: "Aether, ..." asks; "type: ..." types; "new line" / "delete that" edit.
    2. No text field has focus (or you're in Aether): it's for Aether.
    3. Otherwise a small learned model decides (intent.IntentModel: logistic regression on Needle 3's
       sentence embeddings, ~10 ms), its score shifted by context: what you were doing in the last
       25 s (typing or talking) and clear PC commands. Corrections ("that was for you", "type that")
       retrain it, so it learns how you talk.
    Without the model, the same context with simple rules decides.
    """

    def __init__(self, model=None):
        self.model = model      # intent.IntentModel, or None
        self.last = ""          # "type" | "ask"
        self.at = 0.0
        # Typing needs you to have started dictating (the Dictate hotkey, "take dictation", "type: ...").
        # Without that, a focused text field is not enough: voices from a video or another person in the
        # room would be typed into whatever app is in front.
        self.armed_at = 0.0

    @property
    def armed(self) -> bool:
        return time.monotonic() - self.armed_at < ARMED_S

    def arm(self) -> None:
        self.armed_at = time.monotonic()
        self.lean("type")

    def disarm(self) -> None:
        self.armed_at = 0.0
        self.lean("ask")
        self.why = ""           # how the last decision was made, for the widget and the log

    def lean(self, way: str) -> None:
        self.last, self.at = way, time.monotonic()
        if way == "type" and self.armed_at:
            self.armed_at = time.monotonic()  # still dictating: keep it on

    def route(self, text: str, editable: bool) -> tuple[str, str]:
        if START_DICTATION.match(text):
            self.why = "dictation on"
            self.arm()
            return "control", text
        if STOP_DICTATION.match(text):
            self.why = "dictation off"
            self.disarm()
            return "control", text
        m = WAKE.match(text)
        if m:
            self.why = "you said Aether"
            return "ask", (text[m.end():].strip() or text)
        m = TYPE_IT.match(text)
        if m and editable:
            self.why = "you said type"
            self.arm()
            return "type", m.group(1).strip()
        if (UNDO.match(text) or EDIT_ONLY.match(text)) and editable and self.last == "type":
            self.why = "editing"
            return "type", text
        if not editable:
            self.why = "no text field"
            return "ask", text
        if not self.armed:
            self.why = "not dictating"
            return "ask", text
        if _dictation_command(text):
            self.why = "edit command"
            return "type", text
        fresh = time.monotonic() - self.at < MOMENTUM_S
        command = bool(FOR_AETHER.match(text))
        if self.model is not None and self.model.ready:
            score = self.model.logit(text)
            if fresh and self.last == "type":
                score -= 2.0   # mid-text: a question is probably part of what you're writing
            elif fresh and self.last == "ask":
                score += 1.5   # in a conversation: follow-ups stay with Aether
            if command and not re.match(r"^\W*(?:what|who|when|where|why|how|which|can|could|would|will|do|does|did|is|are|should)\b", text, re.I):
                score += 2.5   # "open Spotify", "turn the volume down"
            self.why = f"model {score:+.1f}"
            return ("ask" if score > 0 else "type"), text
        # No model: rules.
        question = command or text.rstrip().endswith("?")
        if fresh and self.last == "type":
            strong = command and not re.match(r"^\W*(?:what|who|when|where|why|how|which|can|could|would|will|do|does|did|is|are|should)\b", text, re.I)
            self.why = "rules, typing"
            return ("ask" if strong else "type"), text
        if fresh and self.last == "ask":
            self.why = "rules, talking"
            return "ask", text
        self.why = "rules"
        return ("ask" if question else "type"), text

    def correct(self, text: str, label: str) -> None:
        if self.model is not None:
            try:
                self.model.learn(text, label)
            except Exception:
                pass


def _dictation_command(text: str) -> bool:
    import dictation as d
    return any(r.match(text) for r in (d.UNDO, d.DEL_WORDS, d.DEL_SENTENCE, d.REPLACE, d.CAPITALIZE, d.ALL_CAPS, d.POLISH))


def _app_name(hwnd: int) -> str:
    """A short name for a window: "Word", "Notepad", "Claude", not its whole title."""
    t = _title(hwnd)
    for sep in (" — ", " – ", " - ", " | "):
        if sep in t:
            t = t.rsplit(sep, 1)[-1]
    t = t.strip()
    return t if len(t) <= 22 else t[:21] + "…"


user32 = ctypes.windll.user32


def _title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def _visible_app(hwnd: int) -> bool:
    cls = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(hwnd, cls, 64)
    return cls.value not in ("Shell_TrayWnd", "Progman", "WorkerW", "Windows.UI.Core.CoreWindow", "XamlExplorerHostIslandWindow")


EDIT_TYPES = {50004, 50030}  # Edit, Document


def _setting(key: str, default):
    try:
        import json, os
        p = os.path.join(os.environ.get("APPDATA", ""), "Zashiron", "Aether", "settings.json")
        with open(p, encoding="utf-8") as f:
            return json.load(f).get(key, default)
    except Exception:
        return default


def _field_id(uia, hwnd: int):
    """Which text field has focus: the window plus the element's runtime id."""
    try:
        el = uia.GetFocusedElement()
        return (hwnd, tuple(el.GetRuntimeId()))
    except Exception:
        return (hwnd, None)


def _field_text(uia) -> str | None:
    """The focused field's text, when the app shares it (Value or Text pattern); None when it doesn't."""
    if uia is None:
        return None
    try:
        from skills.act import _pattern
        el = uia.GetFocusedElement()
        v = _pattern(el, 10002, "IUIAutomationValuePattern")
        if v is not None:
            return str(v.CurrentValue or "")
        t = _pattern(el, 10014, "IUIAutomationTextPattern")
        if t is not None:
            return str(t.DocumentRange.GetText(-1) or "")
    except Exception:
        pass
    return None


def _focus_editable(uia) -> bool:
    """Is there a text field with the keyboard focus (not a password box, not read-only)?"""
    if uia is None:
        return True  # can't tell: let the words decide
    try:
        el = uia.GetFocusedElement()
        if el is None or el.CurrentIsPassword:
            return False
        if el.CurrentControlType in EDIT_TYPES:
            from skills.act import _pattern
            v = _pattern(el, 10002, "IUIAutomationValuePattern")
            return not (v is not None and v.CurrentIsReadOnly)
        # Browsers and Electron apps: an editable element often reports as a group or custom control.
        return bool(el.GetCurrentPropertyValue(30040)) and el.CurrentControlType not in (50000, 50005, 50021)  # IsKeyboardFocusable
    except Exception:
        return False


class VoiceSession:
    def __init__(self, emit, ears, on_utterance, intent=None, polisher=None):
        from openvox.audio.duplex.coordinator import DuplexCoordinator
        from openvox.stt.audio.vad import SileroVAD
        self.emit = emit
        self.ears = ears
        self.on_utterance = on_utterance          # (text) -> None; the brain answers and speaks
        # WebRTC AEC3 with noise suppression and gain control; while it learns the room (2 s) the
        # microphone is muted during playback.
        self.coord = DuplexCoordinator(RATE, backend="auto", warmup_s=2.0, noise_suppression=True, auto_gain_control=True)
        self.vad = SileroVAD(threshold=0.55)
        from acoustics import RoomMonitor
        self.room = RoomMonitor(RATE)   # measures noise, voice level, clipping, echo; picks the processing
        self.player = Player(self.coord)
        self.frames: "collections.deque[np.ndarray]" = collections.deque(maxlen=200)
        self.mic = None
        self.running = False
        self.muted = False
        self.phase = "listening"
        self.heard = ""
        self.saying = ""
        self.utterance: list[np.ndarray] = []
        self.utter_id = 0
        self.speech_run = 0.0
        self.quiet_run = 0.0
        self.echo_floor = 0.002
        # Aether's own voice: levels of what's left of it after the canceller (every frame while it talks,
        # speech or not, since what leaks through *is* speech), and what it said, for the text check.
        self.talk_levels: "collections.deque[float]" = collections.deque(maxlen=int(2.0 * RATE / BLOCK))
        self.said: "collections.deque[tuple[float, str]]" = collections.deque(maxlen=8)
        self.utterance_raw: list[np.ndarray] = []
        self.pre_raw: "collections.deque[np.ndarray]" = collections.deque(maxlen=int(0.3 * RATE / BLOCK))
        self.far_in_utterance = False
        self.barged = False
        self.pre: "collections.deque[np.ndarray]" = collections.deque(maxlen=int(0.3 * RATE / BLOCK))
        self.last_caption = 0.0
        self.recent = np.zeros(0, np.float32)
        self._lock = threading.Lock()
        self.router = Router(intent)
        self.target = 0             # the window voice types into: the last one used that isn't Aether's
        self.editable = False       # it has a text field focused (so words can go there)
        self.went = ""              # where the last thing said went: "typed" | "asked"
        self.last_text = ""         # the last thing heard, for "type that" / "that was for you"
        self._marker = None
        from dictation import Dictation
        self.polisher = polisher    # (text, how) -> reworded text, by the language model; None if there is none
        self.dict = Dictation(style=_setting("dictation_style", "clean"))
        self.field = None           # the text field being dictated into (window, element); a new one starts fresh
        self.last_audio = None      # the utterance just transcribed, for the second pass
        self.voiceid = None         # speaker.VoiceID when "respond only to my voice" is on and you've enrolled
        if _setting("voice_identity", "anyone") == "me":
            try:
                import speaker
                self.voiceid = speaker.VoiceID.load()
            except Exception:
                self.voiceid = None
        self.second = None          # voice_io.SecondPass when dictation accuracy is set to use the GPU
        if _setting("dictation_second_pass", True):
            try:
                import voice_io
                if voice_io.SecondPass.available():
                    self.second = voice_io.SecondPass()
            except Exception:
                self.second = None

    # ---- state out
    def state(self, **kw) -> None:
        for k, v in kw.items():
            setattr(self, k, v)
        if kw.get("saying"):
            self.said.append((time.monotonic(), kw["saying"]))
        self.emit("vstate", phase=self.phase, target=_app_name(self.target) if self.target else "",
                  editable=self.editable and self.router.armed, went=self.went, dictating=self.router.armed,
                  heard=self.heard, saying=self.saying, muted=self.muted, room=getattr(self, "room_warning", ""),
                  aec=getattr(self.coord.aec, "name", ""), **({"error": kw["error"]} if "error" in kw else {}))

    # ---- lifecycle
    def start(self) -> None:
        import sounddevice as sd
        if self.running:
            self.state()
            return
        self.running = True
        q: "collections.deque[np.ndarray]" = collections.deque()
        ready = threading.Event()

        def on_mic(indata, frames, t, status):
            q.append(indata[:, 0].copy())
            ready.set()
        try:
            import mic_hub  # one capture of the microphone shared by every part of Aether
            self.mic = mic_hub.input_stream(samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK, callback=on_mic)
            self.mic.start()
        except Exception as e:
            self.running = False
            self.state(phase="off", error=f"No microphone: {e}")
            return

        def work():
            while self.running:
                ready.wait(0.2)
                ready.clear()
                while q:
                    self._frame(q.popleft())
        threading.Thread(target=work, daemon=True).start()
        threading.Thread(target=self._levels, daemon=True).start()
        threading.Thread(target=self._follow_window, daemon=True).start()
        self.state(phase="listening", heard="", saying="")

    def set_mode(self, mode: str) -> None:
        """Opening with the Dictate hotkey (or "type for me") leans towards typing; there's one mode."""
        if mode == "dictate":
            self.router.arm()
            self.player.stop()
        elif mode == "talk":
            self.router.disarm()
        self._mark()
        self.state()

    def _follow_window(self) -> None:
        """Keeps track of the app you're writing in and whether a text field there has focus, so typing
        goes there even after you click the widget, and the outline marks it."""
        try:
            from skills.act import _automation
            uia = _automation()
        except Exception:
            uia = None
        self.uia = uia
        last_check = 0.0
        while self.running:
            hwnd = user32.GetForegroundWindow()
            t = _title(hwnd)
            now = time.monotonic()
            if hwnd and t and not t.startswith("Aether") and _visible_app(hwnd):
                changed = hwnd != self.target
                if changed or now - last_check > 1.0:
                    last_check = now
                    editable = _focus_editable(uia)
                    fid = _field_id(uia, hwnd) if uia is not None else (hwnd, None)
                    if fid != self.field:
                        self.field = fid
                        self.dict.reset()  # another field: Aether only edits what it typed in this one
                    if changed or editable != self.editable:
                        self.target, self.editable = hwnd, editable
                        self._mark()
                        self.state()
            time.sleep(0.25)
        self._unmark()

    def _mark(self) -> None:
        """The outline shows where your words would be typed, while they would be."""
        try:
            import overlays
            if self._marker is None:
                self._marker = overlays.marker()
            self._marker.live("")
            if self.running and self.target and self.editable and not self.muted and self.router.armed:
                self._marker.show(self.target, "Aether types here · say “stop dictating”")
            else:
                self._marker.hide()
        except Exception:
            pass

    def _unmark(self) -> None:
        if self._marker is not None:
            self._marker.hide()
    def stop(self) -> None:
        self.running = False
        self._unmark()
        self.player.stop()
        self.player.close()
        if self.mic is not None:
            try:
                self.mic.stop()
                self.mic.close()
            except Exception:
                pass
            self.mic = None
        self.utterance = []
        self.state(phase="off")

    # ---- speaking (the Mouth's sink)
    def play(self, sid: str, audio: np.ndarray, sr: int) -> None:
        if not self.running:
            return
        if self.phase != "hearing":
            self.phase = "speaking"
            self.state()
        self.player.play(audio, sr)

    def say(self, text: str) -> None:
        self.state(saying=text, phase="speaking" if self.phase != "hearing" else self.phase)

    def stop_speaking(self) -> None:
        self.player.stop()
        if self.phase == "speaking":
            self.state(phase="listening")

    def set_muted(self, m: bool) -> None:
        if m:
            self.utterance = []
            if self.phase == "hearing":
                self.phase = "listening"
        self.state(muted=m)
        self._mark()

    def send_now(self) -> None:
        if self.phase == "hearing":
            self._finish(force=True)

    def thinking(self) -> None:
        if self.running and self.phase in ("transcribing", "listening"):
            self.state(phase="thinking")

    def answered(self) -> None:
        # Nothing to say (or done): back to listening once the reply has played.
        if self.running and self.phase == "thinking" and not self.player.busy:
            self.state(phase="listening")

    # ---- microphone frames
    def _frame(self, raw: np.ndarray) -> None:
        from openvox.audio.types import AudioFormat, AudioFrame
        clean = self.coord.process(AudioFrame(raw, AudioFormat(RATE), t_start=0.0, seq=0)).samples
        self.recent = np.concatenate([self.recent[-1024:], clean])
        if self.phase == "speaking" and not self.player.busy:
            self.state(phase="listening")
        if self.muted or self.phase in ("transcribing",) or (self.phase == "thinking" and not self.player.busy):
            self.pre.clear()
            self.pre_raw.clear()
            return
        talking = self.player.busy
        level = float(np.sqrt(np.mean(clean * clean))) if len(clean) else 0.0
        speech = self.vad.is_speech(clean)
        self._adapt(raw, clean, speech, talking)
        dt = len(clean) / RATE
        if not speech:
            self.echo_floor = 0.97 * self.echo_floor + 0.03 * level
        voiced = speech and (not talking or self._over_echo(level))

        if self.phase != "hearing":
            self.pre.append(clean)
            self.pre_raw.append(raw)
            self.speech_run = self.speech_run + dt if voiced else max(0.0, self.speech_run - dt * 0.5)
            need = BARGE_S if talking else START_S
            if self.speech_run >= need:
                if talking:
                    self.player.stop()          # you spoke over Aether: it stops and listens
                    self.emit("barge")
                self.barged = talking
                self.far_in_utterance = talking
                self.utter_id += 1
                self.utterance = list(self.pre)
                self.utterance_raw = list(self.pre_raw)
                self.pre.clear()
                self.pre_raw.clear()
                self.quiet_run = 0.0
                self.last_caption = time.monotonic()
                self.state(phase="hearing", heard="", saying="")
            return

        self.utterance.append(clean)
        self.utterance_raw.append(raw)
        self.far_in_utterance = self.far_in_utterance or talking
        self.quiet_run = 0.0 if voiced else self.quiet_run + dt
        now = time.monotonic()
        if now - self.last_caption > (CAPTION_S * 0.65 if self.router.armed else CAPTION_S):
            self.last_caption = now
            audio = np.concatenate(self.utterance)
            uid = self.utter_id
            threading.Thread(target=self._caption, args=(uid, audio), daemon=True).start()
        if self.quiet_run >= END_S:
            self._finish()

    def _over_echo(self, level: float) -> bool:
        """While Aether talks: is this frame clearly someone speaking over it, not its own echo?

        What leaks through the canceller is speech, so the quiet-frame floor (echo_floor) never learns
        it. The leak's level is learned from every frame while Aether talks; an interruption has to be
        well above its usual peaks (2.5x the 80th percentile, +8 dB), ignoring the last BARGE_S (which
        may be you). In the first half second of the first reply there's nothing to compare yet, and
        only very clear speech counts."""
        hist = list(self.talk_levels)
        self.talk_levels.append(level)
        recent = int(BARGE_S * RATE / BLOCK)
        base = max(4.0 * self.echo_floor, 0.01)
        if len(hist) - recent < 25:
            return level > max(base, 0.05)
        leak = float(np.percentile(hist[:-recent], 80))
        return level > max(base, 2.5 * leak)

    def _echo_of_self(self, text: str) -> bool:
        """Is this transcript Aether's own words coming back (said in the last 12 s)?"""
        heard = re.findall(r"[a-z0-9']+", text.lower())
        if len(heard) < 3:
            return False  # "yes", "stop", "go on": too short to tell, and commands matter
        now = time.monotonic()
        said = " ".join(t for at, t in self.said if now - at < 12.0)
        if not said:
            return False
        words = set(re.findall(r"[a-z0-9']+", said.lower()))
        return sum(w in words for w in heard) / len(heard) >= 0.75

    def _log(self, **kw) -> None:
        """One line per utterance in voice-session.jsonl (this PC only; the last 400 kept), so
        recognition and echo problems can be looked into from what really happened."""
        try:
            path = Path(os.environ.get("LOCALAPPDATA", ".")) / "Zashiron" / "Aether" / "voice-session.jsonl"
            line = json.dumps({"t": round(time.time(), 1), **kw, "room": self.room.report,
                               "aec": self.coord.state}, ensure_ascii=False)
            lines = path.read_text(encoding="utf-8").splitlines()[-399:] if path.exists() else []
            path.write_text("\n".join(lines + [line]) + "\n", encoding="utf-8")
        except Exception:
            pass

    def _adapt(self, raw, clean, speech: bool, talking: bool) -> None:
        """Room-adaptive processing: apply a new profile when the room or the microphone changes."""
        try:
            p = self.room.update(raw, clean, speech, talking)
        except Exception:
            return
        if p is not None:
            self.vad.threshold = p.vad_threshold
            self._pending_profile = p
            self.emit("room", reason=p.reason, **self.room.report)
        pending = getattr(self, "_pending_profile", None)
        if pending is not None and not talking:  # never rebuild the processor mid-reply: Aether would hear itself
            self._pending_profile = None
            self.coord.configure(noise_suppression=pending.noise_suppression, auto_gain_control=pending.auto_gain)
        warn = self.room.profile.warnings[0] if self.room.profile.warnings else ""
        if warn != getattr(self, "_room_warning", ""):
            self._room_warning = warn
            self.state(room_warning=warn)

    def _caption(self, uid: int, audio: np.ndarray) -> None:
        try:
            r = self.ears.transcribe(audio)
        except Exception:
            return
        if uid == self.utter_id and self.phase == "hearing" and r["text"]:
            self.state(heard=r["text"])
            if self._marker is not None and self.router.armed and self.editable:
                self._marker.live(r["text"])  # live words on the window you're dictating into

    def _finish(self, force: bool = False) -> None:
        audio = np.concatenate(self.utterance) if self.utterance else np.zeros(0, np.float32)
        raw = np.concatenate(self.utterance_raw) if self.utterance_raw else audio
        far, barged = self.far_in_utterance, self.barged
        self.utterance, self.utterance_raw = [], []
        self.speech_run = 0.0
        if len(audio) / RATE < MIN_S + (0 if force else END_S):
            self.state(phase="listening")
            return
        self.state(phase="transcribing")
        uid = self.utter_id

        # With Aether silent the whole time there's no echo to remove, and the recogniser does better on
        # the microphone as it is than after noise suppression (see RAW_WHEN_QUIET); your voiceprint was
        # enrolled from raw audio too.
        hear = raw if (RAW_WHEN_QUIET and not far and len(raw) == len(audio)) else audio
        dur = round(len(audio) / RATE, 2)

        def run():
            try:
                r = self.ears.transcribe(hear)
            except Exception as e:
                self.state(phase="listening", error=f"Couldn't hear that: {e}")
                return
            if uid != self.utter_id:
                return
            info = dict(dur=dur, text=r["text"], ms=r.get("ms"), src="raw" if hear is raw else "clean",
                        far=far, barge=barged, vad=round(self.vad.threshold, 2))
            if r["text"] and (far or barged) and self._echo_of_self(r["text"]):
                self._log(**info, dropped="own voice")
                self.emit("not_you", text=r["text"], similarity=0.0, reason="own voice")
                self.state(phase="listening", heard="")
                return
            if self.voiceid is not None and r["text"]:
                try:
                    sim, you = self.voiceid.check(raw if not far else audio)
                except Exception:
                    sim, you = 0.0, None
                info["voice_sim"] = round(float(sim), 3)
                # Only clearly someone else is ignored; borderline and short utterances go through.
                if you is False and sim < self.voiceid.threshold - 0.05:
                    self._log(**info, dropped="not your voice")
                    self.emit("not_you", text=r["text"], similarity=round(sim, 3))
                    self.state(phase="listening", heard="", error=f"Ignored “{r['text'][:60]}”: it didn't sound like you.")
                    return
            self._log(**info)
            self.last_audio = audio
            text = r["text"]
            if not text:
                self.state(phase="listening")
                return

            self._route(text)
        threading.Thread(target=run, daemon=True).start()

    def _route(self, text: str) -> None:
        # Fixes for the last decision first.
        if WAS_FOR_YOU.match(text) and self.went == "typed" and self.last_text:
            self.router.correct(self.last_text, "ask")   # learn from it
            self._untype()
            self._ask(self.last_text)
            return
        if TYPE_LAST.match(text) and self.went == "asked" and self.last_text and self.editable:
            self.router.correct(self.last_text, "type")
            self._type(self.last_text, heard=text)
            return
        way, said = self.router.route(text, self.editable)
        if way == "control":
            self._mark()
            self.state(heard=text, phase="listening", saying="")
            return
        if way == "type":
            self._type(said, heard=text)
        else:
            self._ask(said)

    def _ask(self, text: str) -> None:
        self.router.lean("ask")
        self.last_text, self.went = text, "asked"
        self._mark()
        self.state(heard=text, phase="thinking", saying="")
        self.on_utterance(text)

    def _type(self, text: str, heard: str = "") -> None:
        self.router.lean("type")
        self.went = "typed"
        if UNDO.match(text):
            text = "undo"
        import copy
        probe = copy.deepcopy(self.dict).command(text)  # what the command would do, before checking the field
        if probe is not None:
            self._edit(text, probe, heard or text)
            return
        if not self._to_target():
            self.went = ""
            self.state(heard=heard or text, phase="listening", error="I couldn't get back to the window to type there.")
            return
        self.dict.style = _setting("dictation_style", "clean")  # changeable in Studio while dictating
        with self._lock:  # one writer at a time: a correction from the second pass may be typing
            self._sync_field()
            out = self.dict.format(text)
            start = len(self.dict.buffer)
            if out:
                self._keys(0, out)
                self.dict.typed(out)
        if out:
            if self.second is not None and self.last_audio is not None and not TYPE_IT.match(heard or ""):
                audio, self.last_audio = self.last_audio, None
                threading.Thread(target=self._recheck, args=(audio, start, out), daemon=True).start()
        self.last_text = text
        self._mark()
        self.state(heard=heard or text, phase="listening", saying="")

    def _recheck(self, audio, start: int, typed: str) -> None:
        """Second pass: a more accurate transcription corrects what was just typed, in place."""
        try:
            better = self.second.transcribe(audio)
        except Exception:
            return
        if not better or _dictation_command(better):
            return
        with self._lock:
            if not self._sync_field():
                return
            import copy
            if copy.deepcopy(self.dict).revise(start, typed, better) is None:
                return
            if not self._to_target():
                return
            edit = self.dict.revise(start, typed, better)
            self._keys(edit.back, edit.text)
        self.state(heard=better)

    def _sync_field(self) -> bool:
        """Checks the field still ends with what Aether typed (you may have typed or clicked elsewhere in
        it). If it doesn't, Aether forgets its own text there, so it never edits yours. False then."""
        if not self.dict.buffer:
            return True
        now = _field_text(getattr(self, "uia", None))
        if now is None:
            return True  # the app doesn't share its text: trust the field hasn't changed (same field id)
        if now.replace("\r\n", "\n").replace("\r", "\n").endswith(self.dict.buffer):
            return True
        self.dict.reset()
        return False

    def _edit(self, said: str, probe, heard: str) -> None:
        if probe.polish:
            self._polish(probe.polish, heard)
            return
        edit = probe
        if probe.back or probe.text:
            if not self._to_target():
                self.state(heard=heard, phase="listening", error="I couldn't get back to the window to edit there.")
                return
            if not self._sync_field():
                self.state(heard=heard, phase="listening", error="That text changed since I typed it, so I won't edit it.")
                return
            with self._lock:
                edit = self.dict.command(said)
                self._keys(edit.back, edit.text)
        if edit.learn:
            try:
                import vocab
                vocab.add_term(edit.learn[1], heard_as=edit.learn[0])
            except Exception:
                pass
        self._mark()
        self.state(heard=edit.say or heard, phase="listening", saying="")

    def _polish(self, how: str, heard: str) -> None:
        start, part = self.dict.last_part()
        if not part.strip() or self.polisher is None:
            self.state(heard=heard, phase="listening", error="There's nothing of mine to reword here." if self.polisher else "Rewording needs the assistant's model.")
            return
        self.state(heard=f"Rewording ({how})…", phase="thinking")

        def run():
            try:
                new = (self.polisher(part.strip(), how) or "").strip()
            except Exception as e:  # noqa: BLE001
                self.state(phase="listening", error=f"Couldn't reword it: {e}")
                return
            if not new or not self._to_target() or not self._sync_field():
                self.state(phase="listening", error="I couldn't reword that here.")
                return
            edit = self.dict.polished(start, new)
            self._keys(edit.back, edit.text)
            self.state(heard=edit.say, phase="listening")
        threading.Thread(target=run, daemon=True).start()

    def _keys(self, back: int, text: str) -> None:
        from skills.act import _key, _send, _type_unicode
        for _ in range(back):
            _send(_key(0x08), _key(0x08, up=True))
        if text:
            _type_unicode(text)

    def _untype(self) -> None:
        if self.dict.chunks and self._to_target() and self._sync_field():
            edit = self.dict.command("undo")
            self._keys(edit.back, edit.text)
        self.went = ""

    def _to_target(self) -> bool:
        """Brings the target window back to the front if Aether's widget has it. False if that failed."""
        if not self.target or not user32.IsWindow(self.target):
            return False
        fg = user32.GetForegroundWindow()
        if fg == self.target:
            return True
        if fg and not _title(fg).startswith("Aether"):
            self.target = fg  # you've moved on to another app: type there
            return True
        user32.keybd_event(0x12, 0, 0, 0)  # lets this process bring the window back to the front
        user32.SetForegroundWindow(self.target)
        user32.keybd_event(0x12, 0, 2, 0)
        for _ in range(10):
            if user32.GetForegroundWindow() == self.target:
                time.sleep(0.05)
                return True
            time.sleep(0.03)
        return False

    def _levels(self) -> None:
        while self.running:
            time.sleep(1 / LEVEL_HZ)
            if self.player.busy:
                b = bands(self.player.last)
            elif self.phase in ("listening", "hearing") and not self.muted:
                b = bands(self.recent)
            else:
                b = {"low": 0.0, "high": 0.0, "rms": 0.0}
            self.emit("level", **{k: round(v, 3) for k, v in b.items()})
