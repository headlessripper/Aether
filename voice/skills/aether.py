"""Aether itself: read aloud, stop, read the screen, and change how Aether reads. These go
through the running core, so the agent and the reader are one system."""
from __future__ import annotations

import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path

from . import skill

COPYDATA_COMMAND = 0xAE7E


class _CDS(ctypes.Structure):
    _fields_ = [("dwData", ctypes.c_size_t), ("cbData", wintypes.DWORD), ("lpData", ctypes.c_void_p)]


def send_to_core(cmd: dict) -> bool:
    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = wintypes.HWND
    hwnd = user32.FindWindowW("AetherCoreWindow", None)
    if not hwnd:
        return False
    data = json.dumps(cmd).encode("utf-8")
    buf = ctypes.create_string_buffer(data, len(data))
    cds = _CDS(COPYDATA_COMMAND, len(data), ctypes.cast(buf, ctypes.c_void_p))
    result = ctypes.c_size_t(0)
    user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    ok = user32.SendMessageTimeoutW(hwnd, 0x004A, 0, ctypes.addressof(cds), 0x0002, 3000, ctypes.byref(result))
    return bool(ok and result.value)


def _settings_path() -> Path:
    return Path(os.environ["APPDATA"]) / "Zashiron/Aether/settings.json"


def _update_settings(patch: dict) -> None:
    p = _settings_path()
    s = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    s.update(patch)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(s, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    send_to_core({"op": "reload"})


@skill(risk="read", quick=True)
def read_aloud(text: str) -> dict:
    """Read some text aloud in Aether's voice.

    Args:
        text: What to say.
    """
    return {"message": "Reading."} if send_to_core({"op": "speak", "text": text}) else {"error": "Aether isn't running."}


@skill(risk="read", quick=True)
def stop_reading() -> dict:
    """Stop Aether reading aloud."""
    send_to_core({"op": "stop"})
    return {"message": "Stopped."}


@skill(risk="read", quick=True)
def read_screen_area() -> dict:
    """Let the user drag over any text on screen to have it read aloud."""
    return {"message": "Drag over the text to read."} if send_to_core({"op": "read_area"}) else {"error": "Aether isn't running."}


@skill(risk="change", quick=True)
def set_reading_speed(speed: float | None = None, change: float | None = None) -> dict:
    """Change how fast Aether reads aloud.

    Args:
        speed: New speed from 0.6 to 2.0, where 1.0 is normal.
        change: Amount to speed up (positive) or slow down (negative), e.g. 0.1.
    """
    p = _settings_path()
    now = json.loads(p.read_text(encoding="utf-8")).get("speed", 1.0) if p.exists() else 1.0
    new = round(max(0.6, min(2.0, speed if speed is not None else now + (change or 0.1))), 2)
    _update_settings({"speed": new})
    return {"speed": new, "message": f"Reading speed {new}×."}
