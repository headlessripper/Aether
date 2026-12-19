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
import ctypes
import re
import threading
import time

import numpy as np

RATE = 16000
BLOCK = 320                 # 20 ms
START_S = 0.16              # this much speech starts an utterance
END_S = 0.8                 # this much quiet ends it
MIN_S = 0.35                # shorter is a cough, not words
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


class Router:
    """Decides, for each thing said, whether it's text to type or something for Aether.

    1. Explicit beats everything: "Aether, ..." asks; "type: ..." types; "new line" / "delete that" edit.
    2. No text field under your cursor (or you're in Aether): it's for Aether.
    3. Momentum: while you've been typing (last 25 s), you keep typing, even a question that's part of
       your text ("What time works for you?"), unless you say "Aether" or give a PC command. While
       you've been talking with Aether, follow-ups keep going to it.
    4. Otherwise: questions and commands go to Aether; anything else is typed.
    """

    def __init__(self):
        self.last = ""          # "type" | "ask"
        self.at = 0.0

    def lean(self, way: str) -> None:
        self.last, self.at = way, time.monotonic()

    def route(self, text: str, editable: bool) -> tuple[str, str]:
        m = WAKE.match(text)
        if m and text[m.end():].strip():
            return "ask", text[m.end():].strip()
        if m:
            return "ask", text
        m = TYPE_IT.match(text)
        if m and editable:
            return "type", m.group(1).strip()
        if (UNDO.match(text) or EDIT_ONLY.match(text)) and editable and self.last == "type":
            return "type", text
        if not editable:
            return "ask", text
        fresh = time.monotonic() - self.at < MOMENTUM_S
        command = bool(FOR_AETHER.match(text))
        question = command or text.rstrip().endswith("?")
        if fresh and self.last == "type":
            # Mid-text: questions are usually part of what you're writing; clear PC commands aren't.
            strong = bool(FOR_AETHER.match(text)) and not re.match(r"^\W*(?:what|who|when|where|why|how|which|can|could|would|will|do|does|did|is|are|should)\b", text, re.I)
            return ("ask" if strong else "type"), text
        if fresh and self.last == "ask":
            return "ask", text
        return ("ask" if question else "type"), text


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
    def __init__(self, emit, ears, on_utterance):
        from openvox.audio.duplex.coordinator import DuplexCoordinator
        from openvox.stt.audio.vad import SileroVAD
        self.emit = emit
        self.ears = ears
        self.on_utterance = on_utterance          # (text) -> None; the brain answers and speaks
        # WebRTC AEC3 with noise suppression and gain control; while it learns the room (2 s) the
        # microphone is muted during playback.
        self.coord = DuplexCoordinator(RATE, backend="auto", warmup_s=2.0, noise_suppression=True, auto_gain_control=True)
        self.vad = SileroVAD(threshold=0.55)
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
        self.pre: "collections.deque[np.ndarray]" = collections.deque(maxlen=int(0.3 * RATE / BLOCK))
        self.last_caption = 0.0
        self.recent = np.zeros(0, np.float32)
        self._lock = threading.Lock()
        self.router = Router()
        self.target = 0             # the window voice types into: the last one used that isn't Aether's
        self.editable = False       # it has a text field focused (so words can go there)
        self.went = ""              # where the last thing said went: "typed" | "asked"
        self.last_text = ""         # the last thing heard, for "type that" / "that was for you"
        self.typed: list[int] = []  # lengths of what was typed, for "delete that"
        self._marker = None

    # ---- state out
    def state(self, **kw) -> None:
        for k, v in kw.items():
            setattr(self, k, v)
        self.emit("vstate", phase=self.phase, target=_app_name(self.target) if self.target else "",
                  editable=self.editable, went=self.went,
                  heard=self.heard, saying=self.saying, muted=self.muted,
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
            self.mic = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK, callback=on_mic)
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
            self.router.lean("type")
            self.player.stop()
        elif mode == "talk":
            self.router.lean("ask")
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
            if self.running and self.target and self.editable and not self.muted:
                self._marker.show(self.target, "Typing here" if self.router.last == "type" else "Aether can type here")
            else:
                self._marker.hide()
        except Exception:
            pass

    def _unmark(self) -> None:
        if self._marker is not None:
            self._marker.hide()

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


class Router:
    """Decides, for each thing said, whether it's text to type or something for Aether.

    1. Explicit beats everything: "Aether, ..." asks; "type: ..." types; "new line" / "delete that" edit.
    2. No text field under your cursor (or you're in Aether): it's for Aether.
    3. Momentum: while you've been typing (last 25 s), you keep typing, even a question that's part of
       your text ("What time works for you?"), unless you say "Aether" or give a PC command. While
       you've been talking with Aether, follow-ups keep going to it.
    4. Otherwise: questions and commands go to Aether; anything else is typed.
    """

    def __init__(self):
        self.last = ""          # "type" | "ask"
        self.at = 0.0

    def lean(self, way: str) -> None:
        self.last, self.at = way, time.monotonic()

    def route(self, text: str, editable: bool) -> tuple[str, str]:
        m = WAKE.match(text)
        if m and text[m.end():].strip():
            return "ask", text[m.end():].strip()
        if m:
            return "ask", text
        m = TYPE_IT.match(text)
        if m and editable:
            return "type", m.group(1).strip()
        if (UNDO.match(text) or EDIT_ONLY.match(text)) and editable and self.last == "type":
            return "type", text
        if not editable:
            return "ask", text
        fresh = time.monotonic() - self.at < MOMENTUM_S
        command = bool(FOR_AETHER.match(text))
        question = command or text.rstrip().endswith("?")
        if fresh and self.last == "type":
            # Mid-text: questions are usually part of what you're writing; clear PC commands aren't.
            strong = bool(FOR_AETHER.match(text)) and not re.match(r"^\W*(?:what|who|when|where|why|how|which|can|could|would|will|do|does|did|is|are|should)\b", text, re.I)
            return ("ask" if strong else "type"), text
        if fresh and self.last == "ask":
            return "ask", text
        return ("ask" if question else "type"), text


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
    def __init__(self, emit, ears, on_utterance):
        from openvox.audio.duplex.coordinator import DuplexCoordinator
        from openvox.stt.audio.vad import SileroVAD
        self.emit = emit
        self.ears = ears
        self.on_utterance = on_utterance          # (text) -> None; the brain answers and speaks
        # WebRTC AEC3 with noise suppression and gain control; while it learns the room (2 s) the
        # microphone is muted during playback.
        self.coord = DuplexCoordinator(RATE, backend="auto", warmup_s=2.0, noise_suppression=True, auto_gain_control=True)
        self.vad = SileroVAD(threshold=0.55)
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
        self.pre: "collections.deque[np.ndarray]" = collections.deque(maxlen=int(0.3 * RATE / BLOCK))
        self.last_caption = 0.0
        self.recent = np.zeros(0, np.float32)
        self._lock = threading.Lock()
        self.router = Router()
        self.target = 0             # the window voice types into: the last one used that isn't Aether's
        self.editable = False       # it has a text field focused (so words can go there)
        self.went = ""              # where the last thing said went: "typed" | "asked"
        self.last_text = ""         # the last thing heard, for "type that" / "that was for you"
        self.typed: list[int] = []  # lengths of what was typed, for "delete that"
        self._marker = None

    # ---- state out
    def state(self, **kw) -> None:
        for k, v in kw.items():
            setattr(self, k, v)
        self.emit("vstate", phase=self.phase, target=_app_name(self.target) if self.target else "",
                  editable=self.editable, went=self.went,
                  heard=self.heard, saying=self.saying, muted=self.muted,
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
            self.mic = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK, callback=on_mic)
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
        self.mode = mode if mode in ("smart", "dictate", "talk") else "smart"
        self.typed = []
        if self.mode == "dictate":
            self.player.stop()
        self.state(phase="listening" if self.phase in ("speaking", "thinking") else self.phase, saying="")

    def _follow_window(self) -> None:
        """Remembers the app you're in, so dictation types there even after you click the widget."""
        while self.running:
            hwnd = user32.GetForegroundWindow()
            t = _title(hwnd)
            if hwnd and t and not t.startswith("Aether") and hwnd != self.target:
                self.target = hwnd
                if self.mode in ("dictate", "smart"):
                    self.state()
            time.sleep(0.3)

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
            return
        talking = self.player.busy
        level = float(np.sqrt(np.mean(clean * clean))) if len(clean) else 0.0
        speech = self.vad.is_speech(clean)
        dt = len(clean) / RATE
        if not speech:
            self.echo_floor = 0.97 * self.echo_floor + 0.03 * level
        # Over Aether's own voice, only speech well above the canceller's leftovers counts (+12 dB).
        voiced = speech and (not talking or level > max(4.0 * self.echo_floor, 0.01))

        if self.phase != "hearing":
            self.pre.append(clean)
            self.speech_run = self.speech_run + dt if voiced else max(0.0, self.speech_run - dt * 0.5)
            need = BARGE_S if talking else START_S
            if self.speech_run >= need:
                if talking:
                    self.player.stop()          # you spoke over Aether: it stops and listens
                    self.emit("barge")
                self.utter_id += 1
                self.utterance = list(self.pre)
                self.pre.clear()
                self.quiet_run = 0.0
                self.last_caption = time.monotonic()
                self.state(phase="hearing", heard="", saying="")
            return

        self.utterance.append(clean)
        self.quiet_run = 0.0 if voiced else self.quiet_run + dt
        now = time.monotonic()
        if now - self.last_caption > CAPTION_S:
            self.last_caption = now
            audio = np.concatenate(self.utterance)
            uid = self.utter_id
            threading.Thread(target=self._caption, args=(uid, audio), daemon=True).start()
        if self.quiet_run >= END_S:
            self._finish()

    def _caption(self, uid: int, audio: np.ndarray) -> None:
        try:
            r = self.ears.transcribe(audio)
        except Exception:
            return
        if uid == self.utter_id and self.phase == "hearing" and r["text"]:
            self.state(heard=r["text"])

    def _finish(self, force: bool = False) -> None:
        audio = np.concatenate(self.utterance) if self.utterance else np.zeros(0, np.float32)
        self.utterance = []
        self.speech_run = 0.0
        if len(audio) / RATE < MIN_S + (0 if force else END_S):
            self.state(phase="listening")
            return
        self.state(phase="transcribing")
        uid = self.utter_id

        def run():
            try:
                r = self.ears.transcribe(audio)
            except Exception as e:
                self.state(phase="listening", error=f"Couldn't hear that: {e}")
                return
            if uid != self.utter_id:
                return
            text = r["text"]
            if not text:
                self.state(phase="listening")
                return

            self._route(text)
        threading.Thread(target=run, daemon=True).start()

    def _route(self, text: str) -> None:
        # Fixes for the last decision first.
        if WAS_FOR_YOU.match(text) and self.went == "typed" and self.last_text:
            self._untype()
            self._ask(self.last_text)
            return
        if TYPE_LAST.match(text) and self.went == "asked" and self.last_text and self.editable:
            self._type(self.last_text, heard=text)
            return
        way, said = self.router.route(text, self.editable)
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
        from skills.act import _key, _send, _type_unicode
        self.router.lean("type")
        self.went = "typed"
        if UNDO.match(text):
            self._untype()
            self.state(heard=heard or text, phase="listening")
            return
        if not self._to_target():
            self.went = ""
            self.state(heard=heard or text, phase="listening", error="I couldn't get back to the window to type there.")
            return
        out = NEW_PARA.sub("\n\n", NEW_LINE.sub("\n", text))
        out = re.sub(r"[ ,]*\n[ ,]*", "\n", out).strip(" ")
        if self.typed and out and not out.startswith("\n"):
            out = " " + out
        if out:
            _type_unicode(out)
            self.typed.append(len(out))
        self.last_text = text
        self._mark()
        self.state(heard=heard or text, phase="listening", saying="")

    def _untype(self) -> None:
        from skills.act import _key, _send
        n = self.typed.pop() if self.typed else 0
        if n and self._to_target():
            for _ in range(n):
                _send(_key(0x08), _key(0x08, up=True))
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
