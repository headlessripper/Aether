"""Voice mode's typing path against a simulated text field (no keyboard, no microphone)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402

import vocab  # noqa: E402
vocab.USER = Path(tempfile.mkdtemp()) / "voice-vocab.json"  # never the real word list

import voice_session as vs  # noqa: E402
from dictation import Dictation  # noqa: E402


class Field:
    def __init__(self, shares=True):
        self.text, self.shares = "", shares

    def keys(self, back, text):
        if back:
            self.text = self.text[:-back]
        self.text += text


def session(field, polisher=None):
    s = object.__new__(vs.VoiceSession)
    s.router = vs.Router()
    s.router.arm()
    s.dict = Dictation()
    s.polisher = polisher
    s.went = s.last_text = ""
    s.editable = True
    s.uia = None
    s.second = None
    s.last_audio = None
    import threading
    s._lock = threading.Lock()
    s.state = lambda **kw: setattr(s, "last_state", kw)
    s._mark = lambda: None
    s._to_target = lambda: True
    s._keys = field.keys
    vs._field_text = lambda uia: field.text if field.shares else None
    return s


def say(s, text):
    way, said = s.router.route(text, True)
    assert way == "type", (text, way, s.router.why)
    s._type(said, heard=text)


def test_dictate_edit_and_undo():
    f = Field()
    s = session(f)
    for t in ["Please call Pria at five.", "Thanks,", "Sam"]:
        say(s, t)
    assert f.text == "Please call Pria at five. Thanks, Sam"
    say(s, "replace Pria with Priya")
    assert f.text == "Please call Priya at five. Thanks, Sam"
    assert vocab.fix("Can you call pria tomorrow?") == "Can you call Priya tomorrow?"  # learned
    say(s, "undo")
    assert f.text == "Please call Pria at five. Thanks, Sam"
    say(s, "delete the last sentence")
    assert f.text == "Please call Pria at five."


def test_refuses_to_edit_text_you_changed():
    f = Field()
    s = session(f)
    say(s, "Hello there.")
    f.text += " I typed this myself"
    say(s, "delete that")
    assert f.text == "Hello there. I typed this myself"
    assert "changed" in s.last_state.get("error", "")


def test_polish_rewrites_only_on_request_and_undo_restores():
    import threading
    f = Field()
    s = session(f, polisher=lambda text, how: "We would appreciate payment by Friday.")
    say(s, "pay us by friday ok")
    before = f.text
    done = threading.Event()
    orig = s.state
    s.state = lambda **kw: (orig(**kw), kw.get("heard", "").startswith("Reworded") and done.set())
    say(s, "make that more formal")
    assert done.wait(5)
    assert f.text == "We would appreciate payment by Friday."
    say(s, "undo")
    assert f.text == before


def test_second_pass_corrects_in_place():
    import numpy as np
    f = Field()
    s = session(f)

    class Better:
        def transcribe(self, audio):
            return "Print the message to our serial port."
    s.second = Better()
    say(s, "Connect the module.")
    s.last_audio = np.zeros(16000, np.float32)
    s._type("Print the message to our cereal port.", heard="x")
    import time
    for _ in range(50):
        if "serial" in f.text:
            break
        time.sleep(0.02)
    assert f.text == "Connect the module. Print the message to our serial port."
    say(s, "undo")
    assert f.text == "Connect the module."
