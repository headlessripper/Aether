"""Act: using apps on the user's behalf (stage 8), the way docs/ARCHITECTURE.md section 7 lays out.

Observe through UI Automation (names, roles and positions of a window's controls: clicking a
button by name beats finding it in pixels), act with UIA patterns first (Invoke, Toggle, Select,
Expand, SetValue) and real input only when an app offers nothing else, then look again.

Safety, non-negotiable:
  * a banner is on screen while Aether acts; Esc stops it at once;
  * if the user moves the mouse, Aether stops (they want their PC back);
  * it asks first before anything that sends, deletes, buys, installs or submits;
  * it never types into password fields;
  * every action is written to act-log.jsonl.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import threading
import time
from ctypes import wintypes
from pathlib import Path

from . import confirm, skill

user32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # real pixels, like UI Automation and the OCR
except Exception:
    pass
LOG = Path(os.environ.get("LOCALAPPDATA", ".")) / "Zashiron" / "Aether" / "act-log.jsonl"

RISKY = re.compile(r"\b(send|delete|remove|erase|discard|trash|buy|purchase|pay|checkout|place order|order now|"
                   r"install|uninstall|submit|post|publish|transfer|confirm|format|reset|sign out|log ?out|empty)\b", re.I)
CHAT_APPS = re.compile(r"outlook|olk|thunderbird|mail|teams|slack|discord|whatsapp|telegram|signal|messenger", re.I)

INTERACTIVE = {50000: "button", 50002: "checkbox", 50003: "combobox", 50004: "edit", 50005: "link", 50007: "list item",
               50011: "menu item", 50013: "radio", 50015: "slider", 50019: "tab", 50024: "tree item", 50031: "split button",
               50029: "data item", 50030: "document"}

_uia = None
_seen: dict[int, object] = {}       # numbers from the last look_at_window -> elements
_mouse_at: tuple[int, int] | None = None


# ---------------------------------------------------------------- UI Automation

def _automation():
    global _uia
    ctypes.windll.ole32.CoInitialize(None)  # this thread may be new to COM; harmless if it isn't
    if _uia is None:
        import comtypes.client
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen.UIAutomationClient import CUIAutomation, IUIAutomation
        _uia = comtypes.client.CreateObject(CUIAutomation._reg_clsid_, interface=IUIAutomation)
    return _uia


def _pattern(el, pid: int, iface_name: str):
    from comtypes.gen import UIAutomationClient as U
    try:
        unk = el.GetCurrentPattern(pid)
        return unk.QueryInterface(getattr(U, iface_name)) if unk else None
    except Exception:
        return None


def _foreground() -> int:
    return user32.GetForegroundWindow()


def _title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _process(hwnd: int) -> str:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid.value)
    if not h:
        return ""
    buf = ctypes.create_unicode_buffer(260)
    size = wintypes.DWORD(260)
    ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
    ctypes.windll.kernel32.CloseHandle(h)
    return os.path.basename(buf.value).lower()


def _windows() -> list[tuple[int, str, str]]:
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, 4):  # visible, no owner
            t = _title(hwnd)
            if t and t not in ("Program Manager",) and not t.startswith("Aether"):
                found.append((hwnd, t, _process(hwnd)))
        return True
    user32.EnumWindows(each, 0)
    return found


def _rect(el) -> tuple[int, int, int, int]:
    r = el.CurrentBoundingRectangle
    return r.left, r.top, r.right, r.bottom


# ---------------------------------------------------------------- safety

class _Banner:
    """The "Aether is using your PC" bar (native, see overlays.py), top centre, while it acts."""

    def show(self) -> None:
        try:
            import overlays
            overlays.banner().show()
        except Exception:
            pass


_banner = _Banner()


class Stopped(Exception):
    pass


def _guard() -> None:
    """Before every action: Esc pressed, or the user moved the mouse, means stop."""
    if user32.GetAsyncKeyState(0x1B) & 0x8001:
        raise Stopped("You pressed Esc, so I stopped.")
    if _mouse_at is not None:
        p = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        if abs(p.x - _mouse_at[0]) > 30 or abs(p.y - _mouse_at[1]) > 30:
            raise Stopped("You moved the mouse, so I stopped and left the PC to you.")
    _banner.show()


def _begin() -> None:
    global _mouse_at
    user32.GetAsyncKeyState(0x1B)  # clears the "pressed since last call" bit
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    _mouse_at = (p.x, p.y)
    _banner.show()


def _log(action: str, **kw) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "action": action, **kw}, default=str) + "\n")
    except Exception:
        pass


def _stopped(e: Stopped) -> dict:
    _log("stopped", reason=str(e))
    return {"error": str(e), "stopped": True}


# ---------------------------------------------------------------- input

class _KI(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _MI(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _IU(ctypes.Union):
    _fields_ = [("ki", _KI), ("mi", _MI), ("pad", ctypes.c_byte * 32)]


class _IN(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _IU)]


def _send(*inputs: _IN) -> None:
    arr = (_IN * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(_IN))


def _key(vk: int = 0, scan: int = 0, up: bool = False, unicode: bool = False) -> _IN:
    flags = (0x0002 if up else 0) | (0x0004 if unicode else 0)
    return _IN(1, _IU(ki=_KI(vk, scan, flags, 0, 0)))


def _type_unicode(text: str) -> None:
    for ch in text:
        if ch == "\n":
            _send(_key(0x0D), _key(0x0D, up=True))
        else:
            data = ch.encode("utf-16-le")
            for i in range(0, len(data), 2):
                code = int.from_bytes(data[i:i + 2], "little")
                _send(_key(scan=code, unicode=True), _key(scan=code, up=True, unicode=True))
        time.sleep(0.004)


def _click_at(x: int, y: int) -> None:
    global _mouse_at
    user32.SetCursorPos(x, y)
    _send(_IN(0, _IU(mi=_MI(0, 0, 0, 0x0002, 0, 0))), _IN(0, _IU(mi=_MI(0, 0, 0, 0x0004, 0, 0))))
    _mouse_at = (x, y)  # Aether moved it, not the user


VK = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
      "esc": 0x1B, "escape": 0x1B, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "home": 0x24, "end": 0x23,
      "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "insert": 0x2D,
      **{f"f{i}": 0x6F + i for i in range(1, 13)}}


# ---------------------------------------------------------------- skills

@skill(risk="read")
def look_at_window(window: str = "") -> dict:
    """See what's in an app window: its buttons, fields, menus, tabs and links, numbered so you can click or type
    into them. Use this before click_control or type_text.

    Args:
        window: Part of the window's title or app name, e.g. "Notepad" or "Settings". Empty means the window
            the user is using now.
    """
    uia = _automation()
    hwnd = _find_window(window) if window else _foreground()
    if not hwnd:
        return {"error": f"No open window matches '{window}'.", "windows": [t for _, t, _ in _windows()][:15]}
    root = uia.ElementFromHandle(hwnd)
    cond = uia.CreateTrueCondition()
    found = root.FindAll(4, cond)  # TreeScope_Descendants
    _seen.clear()
    controls = []
    for i in range(min(found.Length, 2500)):
        el = found.GetElement(i)
        try:
            kind = INTERACTIVE.get(el.CurrentControlType)
            if not kind or el.CurrentIsOffscreen:
                continue
            name = (el.CurrentName or "").strip()
            l, t, r, b = _rect(el)
            if r - l < 2 or b - t < 2:
                continue
            n = len(_seen) + 1
            _seen[n] = el
            item = {"n": n, "type": kind, "name": name[:80]}
            if kind == "edit" or kind == "combobox":
                v = _pattern(el, 10002, "IUIAutomationValuePattern")
                if v is not None:
                    try:
                        item["value"] = (v.CurrentValue or "")[:80]
                    except Exception:
                        pass
                if el.CurrentIsPassword:
                    item["password"] = True
            if not el.CurrentIsEnabled:
                item["disabled"] = True
            controls.append(item)
        except Exception:
            continue
        if len(controls) >= 150:
            break
    out = {"window": _title(hwnd), "app": _process(hwnd), "controls": controls,
           "message": f"{len(controls)} controls in {_title(hwnd)}."}
    global _text_lines
    _text_lines = []
    if len(controls) < 8:
        # The app shows little to UI Automation (many browsers and games): read its text with OCR, so
        # click_control can still click words on screen.
        from .screen import ocr, window_rect
        r = ocr(*window_rect(hwnd))
        _text_lines = r.get("lines", [])
        out["text_on_screen"] = [l["text"] for l in _text_lines][:120]
        out["message"] += " It shows little to accessibility, so its text was read from the screen; click_control can click that text."
    _log("look", window=_title(hwnd), controls=len(controls), ocr_lines=len(_text_lines))
    return out


_text_lines: list[dict] = []


def _text_point(control: str) -> tuple[int, int] | None:
    """Where some on-screen text is (from the last look's OCR), to click it."""
    want = control.strip().lower()
    for exact in (True, False):
        for l in _text_lines:
            t = l["text"].strip().lower()
            if (t == want) if exact else (want and want in t):
                r = l["rect"]
                i = t.find(want)
                frac = (i + len(want) / 2) / max(1, len(t))
                return int(r["x"] + r["w"] * frac), int(r["y"] + r["h"] / 2)
    return None


def _find_window(text: str) -> int:
    text = text.lower()
    best = 0
    for hwnd, title, proc in _windows():
        if text in title.lower() or text in proc:
            return hwnd
        if not best and any(w in title.lower() for w in text.split() if len(w) > 2):
            best = hwnd
    return best


def _target(control: str):
    """A control by its number from look_at_window ("12" or "#12"), or by its name."""
    m = re.fullmatch(r"#?(\d+)", control.strip())
    if m and int(m.group(1)) in _seen:
        return _seen[int(m.group(1))]
    want = control.strip().lower()
    for el in _seen.values():
        try:
            if (el.CurrentName or "").strip().lower() == want:
                return el
        except Exception:
            pass
    for el in _seen.values():
        try:
            if want and want in (el.CurrentName or "").lower():
                return el
        except Exception:
            pass
    return None


@skill(risk="act")
def click_control(control: str) -> dict:
    """Click a button, link, menu item, tab, checkbox or list item in the window last looked at.

    Args:
        control: Its number from look_at_window (e.g. "12"), or its exact name (e.g. "Save").
    """
    _begin()
    try:
        el = _target(control)
        if el is None:
            pt = _text_point(control)
            if pt is None:
                return {"error": f"I can't find '{control}'. Call look_at_window first."}
            if RISKY.search(control) and not confirm(f"Should I click \u201c{control}\u201d in {_title(_foreground())}?"):
                return {"error": "The user said no, so I didn't click it."}
            _guard()
            _click_at(*pt)
            _log("click", control=control, window=_title(_foreground()), how="ocr+mouse", at=pt)
            time.sleep(0.3)
            return {"message": f"Clicked {control}.", "how": "mouse"}
        name = el.CurrentName or control
        window = _title(_foreground())
        if RISKY.search(name) and not confirm(f"Should I click “{name}” in {window}?"):
            _log("declined", control=name)
            return {"error": "The user said no, so I didn't click it."}
        _guard()
        how = "invoke"
        if (p := _pattern(el, 10000, "IUIAutomationInvokePattern")) is not None:
            p.Invoke()
        elif (p := _pattern(el, 10015, "IUIAutomationTogglePattern")) is not None:
            p.Toggle()
            how = "toggle"
        elif (p := _pattern(el, 10010, "IUIAutomationSelectionItemPattern")) is not None:
            p.Select()
            how = "select"
        elif (p := _pattern(el, 10005, "IUIAutomationExpandCollapsePattern")) is not None:
            p.Expand()
            how = "expand"
        else:
            l, t, r, b = _rect(el)
            _click_at((l + r) // 2, (t + b) // 2)
            how = "mouse"
        _log("click", control=name, window=window, how=how)
        time.sleep(0.3)
        return {"message": f"Clicked {name}.", "how": how}
    except Stopped as e:
        return _stopped(e)


@skill(risk="act")
def type_text(text: str, control: str = "") -> dict:
    """Type text into a field of the window last looked at, or wherever the cursor is.

    Args:
        text: What to type.
        control: The field's number from look_at_window or its name. Empty types at the cursor.
    """
    _begin()
    try:
        el = _target(control) if control else _automation().GetFocusedElement()
        if control and el is None:
            return {"error": f"I can't find '{control}'. Call look_at_window first."}
        if el is not None and el.CurrentIsPassword:
            _log("refused", reason="password field")
            return {"error": "That's a password field. I never type into those; please type it yourself."}
        _guard()
        if el is not None and control:
            try:
                el.SetFocus()
            except Exception:
                pass
            time.sleep(0.1)
        v = _pattern(el, 10002, "IUIAutomationValuePattern") if el is not None and control else None
        if v is not None and not v.CurrentIsReadOnly and not (v.CurrentValue or ""):
            v.SetValue(text)
            how = "value"
        else:
            _type_unicode(text)
            how = "keys"
        _log("type", chars=len(text), control=(el.CurrentName if el is not None else ""), window=_title(_foreground()), how=how)
        return {"message": f"Typed {len(text)} characters."}
    except Stopped as e:
        return _stopped(e)


@skill(risk="act")
def press_keys(keys: str) -> dict:
    """Press a key or shortcut in the app the user is using, e.g. "ctrl+s", "enter", "alt+tab", "ctrl+shift+t".

    Args:
        keys: Keys joined with +.
    """
    _begin()
    try:
        parts = [k.strip().lower() for k in keys.split("+") if k.strip()]
        codes = []
        for k in parts:
            if k in VK:
                codes.append(VK[k])
            elif len(k) == 1:
                codes.append(user32.VkKeyScanW(ord(k)) & 0xFF)
            else:
                return {"error": f"I don't know the key '{k}'."}
        hwnd = _foreground()
        sending = ("enter" in parts or "return" in parts) and CHAT_APPS.search(_process(hwnd) + " " + _title(hwnd))
        deleting = "delete" in parts or "del" in parts
        if (sending or deleting) and not confirm(f"Should I press {keys} in {_title(hwnd)}? It may {'send' if sending else 'delete'} something."):
            return {"error": "The user said no, so I didn't press it."}
        _guard()
        _send(*[_key(c) for c in codes], *[_key(c, up=True) for c in reversed(codes)])
        _log("keys", keys=keys, window=_title(hwnd))
        time.sleep(0.2)
        return {"message": f"Pressed {keys}."}
    except Stopped as e:
        return _stopped(e)


@skill(risk="act", quick=True)
def focus_window(window: str) -> dict:
    """Bring an open app window to the front.

    Args:
        window: Part of its title or app name, e.g. "Word", "Chrome", "Budget.xlsx".
    """
    hwnd = _find_window(window)
    if not hwnd:
        return {"error": f"No open window matches '{window}'.", "windows": [t for _, t, _ in _windows()][:15]}
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
    user32.keybd_event(0x12, 0, 0, 0)  # lets a background process bring a window forward
    user32.SetForegroundWindow(hwnd)
    user32.keybd_event(0x12, 0, 2, 0)
    _log("focus", window=_title(hwnd))
    return {"message": f"Switched to {_title(hwnd)}."}


@skill(risk="read")
def list_windows() -> dict:
    """The app windows open right now, front-most first."""
    wins = [{"title": t, "app": p} for _, t, p in _windows()][:30]
    return {"windows": wins, "message": f"{len(wins)} windows open."}
