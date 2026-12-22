"""Native on-screen marks, drawn with plain Win32 (no tkinter: Tk must live on one thread and
aborts the whole process when it doesn't).

  Marker  a thin outline around the window Aether's voice types into, with a small tag on its top
          edge ("Aether types here"). Click-through, never takes focus.
  Banner  "Aether is using your PC · Esc stops it", top centre, while the assistant acts.

Each runs its own window on its own thread with its own message loop; other threads only set
fields and post a message, so they are safe to drive from anywhere.
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
dwmapi = ctypes.windll.dwmapi
kernel32 = ctypes.windll.kernel32

WS_POPUP = 0x80000000
WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80000, 0x20, 0x8, 0x80, 0x08000000
LWA_COLORKEY, LWA_ALPHA = 0x1, 0x2
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x10, 0x40
WM_PAINT, WM_TIMER, WM_DESTROY, WM_APP = 0x000F, 0x0113, 0x0002, 0x8000
HWND_TOPMOST = -1
KEY = 0x00FF00FF            # magenta: transparent
ACCENT = 0x00F59B8F         # BGR of #8f9bf5, Aether's listening indigo
INK = 0x00E7E4E4            # #e4e4e7
PANEL = 0x001B1818          # #18181b

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetForegroundWindow.restype = wintypes.HWND


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wintypes.HDC), ("fErase", wintypes.BOOL), ("rcPaint", wintypes.RECT), ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL), ("rgbReserved", ctypes.c_byte * 32)]


def dpi_aware() -> None:
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def frame_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """The window's visible bounds (without Windows 11's invisible resize borders)."""
    r = wintypes.RECT()
    if dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
    return r.left, r.top, r.right, r.bottom


def _font(px: int):
    return gdi32.CreateFontW(-px, 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")


def _fill(hdc, l, t, r, b, color) -> None:
    br = gdi32.CreateSolidBrush(color)
    rc = wintypes.RECT(l, t, r, b)
    user32.FillRect(hdc, ctypes.byref(rc), br)
    gdi32.DeleteObject(br)


def _round(hdc, l, t, r, b, radius, color) -> None:
    br = gdi32.CreateSolidBrush(color)
    pen = gdi32.CreatePen(0, 1, color)
    ob, op = gdi32.SelectObject(hdc, br), gdi32.SelectObject(hdc, pen)
    gdi32.RoundRect(hdc, l, t, r, b, radius, radius)
    gdi32.SelectObject(hdc, ob)
    gdi32.SelectObject(hdc, op)
    gdi32.DeleteObject(br)
    gdi32.DeleteObject(pen)


def _text_width(hdc, font, text: str) -> int:
    old = gdi32.SelectObject(hdc, font)
    size = wintypes.SIZE()
    gdi32.GetTextExtentPoint32W(hdc, text, len(text), ctypes.byref(size))
    gdi32.SelectObject(hdc, old)
    return size.cx


class _Overlay:
    """One click-through, never-focused topmost window, painted by paint(hdc, w, h)."""
    _count = 0

    def __init__(self, alpha: int = 255):
        self.alpha = alpha
        self.hwnd = None
        self.ready = threading.Event()
        self.rect = (0, 0, 0, 0)
        self.visible = False
        self._proc = WNDPROC(self._wndproc)  # kept alive for as long as the window
        threading.Thread(target=self._run, daemon=True).start()
        self.ready.wait(2)

    def _run(self) -> None:
        dpi_aware()
        _Overlay._count += 1
        cls = f"AetherOverlay{id(self)}"
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW(ctypes.sizeof(WNDCLASSEXW), 0, self._proc, 0, 0, hinst, None, None, None, None, cls, None)
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
                                           cls, "Aether mark", WS_POPUP, 0, 0, 1, 1, None, None, hinst, None)
        user32.SetLayeredWindowAttributes(self.hwnd, KEY, self.alpha, LWA_COLORKEY | LWA_ALPHA)
        user32.SetTimer(self.hwnd, 1, 120, None)
        self.ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _wndproc(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                l, t, r, b = self.rect
                _fill(hdc, 0, 0, r - l, b - t, KEY)
                self.paint(hdc, r - l, b - t)
                user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == WM_TIMER or msg == WM_APP:
                self._sync()
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def _place(self, rect: tuple[int, int, int, int] | None) -> None:
        if rect is None:
            if self.visible:
                user32.ShowWindow(self.hwnd, SW_HIDE)
                self.visible = False
            return
        if rect != self.rect or not self.visible:
            self.rect = rect
            l, t, r, b = rect
            user32.SetWindowPos(self.hwnd, wintypes.HWND(HWND_TOPMOST), l, t, r - l, b - t, SWP_NOACTIVATE | SWP_SHOWWINDOW)
            user32.InvalidateRect(self.hwnd, None, True)
            self.visible = True

    def poke(self) -> None:
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP, 0, 0)

    # subclasses
    def _sync(self) -> None: ...
    def paint(self, hdc, w: int, h: int) -> None: ...


class Marker(_Overlay):
    """Outlines the window voice types into while that's where your words would go."""
    TAG_H = 22

    def __init__(self):
        self.target = 0
        self.label = "Aether types here"
        self.caption = ""      # live words while you dictate, shown in a pill at the bottom of the window
        self.on = False
        self.font = _font(12)
        self.cfont = _font(15)
        super().__init__(alpha=235)

    def live(self, text: str) -> None:
        """Shows what you're saying as you say it (empty hides it)."""
        if text != self.caption:
            self.caption = text
            self.poke()

    def show(self, hwnd: int, label: str = "") -> None:
        self.target, self.on = hwnd, bool(hwnd)
        if label:
            self.label = label
        self.poke()

    def hide(self) -> None:
        self.on = False
        self.poke()

    def _sync(self) -> None:
        h = self.target
        ok = (self.on and h and user32.IsWindow(h) and user32.IsWindowVisible(h) and not user32.IsIconic(h))
        r = frame_rect(h) if ok else None
        if r is None or r[2] - r[0] < 80 or r[3] - r[1] < 40:
            self._place(None)
            return
        l, t, rr, b = r
        self._place((l - 2, t - self.TAG_H + 2, rr + 2, b + 2))  # room above for the tag

    def paint(self, hdc, w: int, h: int) -> None:
        top = self.TAG_H - 2
        for (l, t, r, b) in ((0, top, w, top + 2), (0, h - 2, w, h), (0, top, 2, h), (w - 2, top, w, h)):
            _fill(hdc, l, t, r, b, ACCENT)
        tw = _text_width(hdc, self.font, self.label) + 20
        x = max(0, w - tw - 12)
        _round(hdc, x, 0, x + tw, top + 6, 10, ACCENT)
        old = gdi32.SelectObject(hdc, self.font)
        gdi32.SetBkMode(hdc, 1)
        gdi32.SetTextColor(hdc, 0x00140F0F)
        rc = wintypes.RECT(x, 1, x + tw, top + 1)
        user32.DrawTextW(hdc, self.label, -1, ctypes.byref(rc), 0x1 | 0x4 | 0x20)  # centre, vcentre, single line
        gdi32.SelectObject(hdc, old)
        if self.caption:
            self._paint_caption(hdc, w, h)

    def _paint_caption(self, hdc, w: int, h: int) -> None:
        text, limit = self.caption, int(w * 0.7)
        old = gdi32.SelectObject(hdc, self.cfont)
        while " " in text and _text_width(hdc, self.cfont, "… " + text) + 36 > limit:
            text = text.split(" ", 1)[1]  # drop the oldest word, keep the newest
        if text != self.caption:
            text = "… " + text.lstrip()
        tw = _text_width(hdc, self.cfont, text) + 36
        ph = 38
        x, y = (w - tw) // 2, h - ph - 24
        if y < self.TAG_H + 20:
            gdi32.SelectObject(hdc, old)
            return
        _round(hdc, x, y, x + tw, y + ph, 18, 0x00261C1A)
        gdi32.SetBkMode(hdc, 1)
        gdi32.SetTextColor(hdc, 0x00F5EEEC)
        rc = wintypes.RECT(x, y, x + tw, y + ph)
        user32.DrawTextW(hdc, text, -1, ctypes.byref(rc), 0x1 | 0x4 | 0x20)
        gdi32.SelectObject(hdc, old)


class Banner(_Overlay):
    """Top-centre bar while the assistant uses the PC. show() keeps it up for 4 s."""

    def __init__(self):
        self.until = 0.0
        self.text = "Aether is using your PC · Esc stops it"
        self.font = _font(13)
        super().__init__(alpha=240)

    def show(self, text: str = "") -> None:
        if text:
            self.text = text
        self.until = time.monotonic() + 4.0
        self.poke()

    def _sync(self) -> None:
        if time.monotonic() > self.until:
            self._place(None)
            return
        hdc = user32.GetDC(None)
        w = _text_width(hdc, self.font, self.text) + 48
        user32.ReleaseDC(None, hdc)
        sw = user32.GetSystemMetrics(0)
        self._place(((sw - w) // 2, 12, (sw + w) // 2, 12 + 34))

    def paint(self, hdc, w: int, h: int) -> None:
        _round(hdc, 0, 0, w, h, 16, PANEL)
        _round(hdc, 14, h // 2 - 4, 22, h // 2 + 4, 8, ACCENT)
        old = gdi32.SelectObject(hdc, self.font)
        gdi32.SetBkMode(hdc, 1)
        gdi32.SetTextColor(hdc, INK)
        rc = wintypes.RECT(30, 0, w - 8, h)
        user32.DrawTextW(hdc, self.text, -1, ctypes.byref(rc), 0x4 | 0x20)
        gdi32.SelectObject(hdc, old)


_lock = threading.Lock()
_marker: Marker | None = None
_banner: Banner | None = None


def marker() -> Marker:
    global _marker
    with _lock:
        if _marker is None:
            _marker = Marker()
        return _marker


def banner() -> Banner:
    global _banner
    with _lock:
        if _banner is None:
            _banner = Banner()
        return _banner
