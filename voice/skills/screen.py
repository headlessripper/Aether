"""Seeing the screen: the text on it, read with Aether's own OCR (the same as drag-to-read)."""
from __future__ import annotations

import ctypes
import json
import subprocess
from ctypes import wintypes
from pathlib import Path

from . import skill

user32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # real pixels, the same ones the OCR reports
except Exception:
    pass


def core_exe() -> Path | None:
    here = Path(__file__).resolve()
    for d in [here.parents[2], *here.parents[2].parents]:
        for p in (d / "aether-core.exe", d / "target" / "release" / "aether-core.exe"):
            if p.exists():
                return p
    return None


def ocr(left: int, top: int, width: int, height: int) -> dict:
    """{"text", "lines": [{"text", "rect": {x, y, w, h}}]} in screen pixels."""
    exe = core_exe()
    if exe is None:
        return {"error": "aether-core.exe wasn't found."}
    out = subprocess.run([str(exe), "--extract", str(left), str(top), str(width), str(height)], capture_output=True,
                         text=True, encoding="utf-8", timeout=20, creationflags=0x08000000)
    try:
        r = json.loads(out.stdout)
    except Exception:
        return {"error": "The screen couldn't be read."}
    return {"text": r.get("text", ""), "lines": [{"text": l["text"], "rect": l["rect"]} for l in r.get("lines", [])]}


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def screen_rect() -> tuple[int, int, int, int]:
    return (user32.GetSystemMetrics(76), user32.GetSystemMetrics(77), user32.GetSystemMetrics(78), user32.GetSystemMetrics(79))


@skill(risk="read")
def read_screen(window: str = "") -> dict:
    """Read the text that's on the screen right now (or in one window), e.g. to answer "what does this error say?".

    Args:
        window: Part of a window's title or app name. Empty reads the window the user is using.
    """
    from .act import _find_window, _foreground, _title
    hwnd = _find_window(window) if window else _foreground()
    rect = window_rect(hwnd) if hwnd else screen_rect()
    r = ocr(*rect)
    if "error" in r:
        return r
    return {"window": _title(hwnd) if hwnd else "screen", "text": r["text"][:6000],
            "message": f"Read {len(r['text'])} characters from {_title(hwnd) if hwnd else 'the screen'}."}
