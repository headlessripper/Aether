"""Act mode's eyes: Qwen2.5-VL-3B finds things on screen that Windows' accessibility tree and OCR
can't (icons, canvas apps, games, custom-drawn buttons).

    eyes = vision.Eyes()            # the model starts on first use, stops after IDLE_S unused
    eyes.locate("the blue Send button", (left, top, right, bottom))   -> (x, y) on screen, or None
    eyes.describe((left, top, right, bottom), "What's in this window?") -> text

LFM stays the planner; this is a tool it reaches through click_control. The model runs in the
llama.cpp CUDA build's server with its vision projector (models/vision/, setup_models.py --vision),
on the GPU when there's room, else the CPU (slow: tens of seconds per look).

Qwen2.5-VL answers a "locate" with a box in the pixels of the image it was given. The screenshot
is resized here to sides that are multiples of 28 (its patch grid), so llama.cpp passes it through
unchanged and the box maps straight back to the screen.
"""
from __future__ import annotations

import base64
import io
import json
import re
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

IDLE_S = 180
MAX_SIDE = 1288          # with --image-max-tokens 1296: 1288x728 is 1,196 image tokens
GRID = 28
MIN_TOKENS = 1024
MAX_TOKENS = 1296       # --image-max-tokens; Qwen-VL grounding wants at least 1024 (--image-min-tokens)


def models() -> Path:
    from setup_models import models_dir
    return models_dir()


def available() -> bool:
    d = models() / "vision"
    return (d / ".ready").exists() and any(d.glob("mmproj-*.gguf")) and \
        (models() / "llama.cpp-cuda" / "llama-server.exe").exists()


def grab(rect: tuple[int, int, int, int]):
    """A screenshot of rect (left, top, right, bottom) in screen pixels."""
    from PIL import ImageGrab
    return ImageGrab.grab(bbox=rect, all_screens=True)


def fit(img):
    """Resize to multiples of 28 within the image token budget (one token per 28x28 patch, at most
    MAX_TOKENS), so llama.cpp doesn't resize it again and the model's box maps straight back.
    Returns (image, scale_x, scale_y)."""
    import math
    w, h = img.size
    k = min(1.0, MAX_SIDE / max(w, h), math.sqrt(MAX_TOKENS * GRID * GRID / (w * h)))
    nw, nh = max(GRID, math.floor(w * k / GRID) * GRID), max(GRID, math.floor(h * k / GRID) * GRID)
    if (nw // GRID) * (nh // GRID) < MIN_TOKENS:  # small window: scale up, or llama.cpp would
        k = math.sqrt(MIN_TOKENS * GRID * GRID / (w * h))
        nw, nh = math.ceil(w * k / GRID) * GRID, math.ceil(h * k / GRID) * GRID
    return img.resize((nw, nh)), w / nw, h / nh


def parse_box(text: str) -> tuple[float, float, float, float] | None:
    """The first box in a Qwen2.5-VL answer: {"bbox_2d": [x1, y1, x2, y2]} or a bare [x1, y1, x2, y2]."""
    m = re.search(r'"bbox_2d"\s*:\s*\[\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\]', text) \
        or re.search(r'\[\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\]', text)
    if not m:
        return None
    x1, y1, x2, y2 = (float(v) for v in m.groups())
    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1
    return x1, y1, x2, y2


class Eyes:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.port = 0
        self.device = ""
        self.last = time.time()
        self.lock = threading.Lock()
        threading.Thread(target=self._idle, daemon=True).start()

    def _idle(self) -> None:
        while True:
            time.sleep(15)
            if self.proc is not None and time.time() - self.last > IDLE_S:
                with self.lock:
                    self.stop()

    def _start(self, gpu: bool) -> bool:
        d = models() / "vision"
        model = next(d.glob("Qwen2.5-VL-*.gguf"))
        mmproj = next(d.glob("mmproj-*.gguf"))
        exe = models() / "llama.cpp-cuda" / "llama-server.exe"
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        args = [str(exe), "-m", str(model), "--mmproj", str(mmproj), "--host", "127.0.0.1", "--port", str(self.port),
                "-c", "3072", "-np", "1", "--no-webui", "--temp", "0",
                "--image-min-tokens", str(MIN_TOKENS), "--image-max-tokens", str(MAX_TOKENS)]
        # (The default 2,116-token image budget plus the model overflows a 4 GB GPU into shared memory,
        # where Windows makes it ~1000x slower rather than failing.)
        args += ["-ngl", "99"] if gpu else ["-ngl", "0", "--no-mmproj-offload"]
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
        try:
            from aether_brain import _kill_with_us
            _kill_with_us(self.proc)
        except Exception:
            pass
        deadline = time.time() + 90
        while time.time() < deadline and self.proc.poll() is None:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=1) as r:
                    if b"ok" in r.read():
                        self.device = "gpu" if gpu else "cpu"
                        return True
            except Exception:
                time.sleep(0.3)
        self.stop()
        return False

    def ensure(self) -> None:
        with self.lock:
            if self.proc is not None and self.proc.poll() is None:
                return
            if not available():
                raise RuntimeError("The vision model isn't installed (setup_models.py --vision).")
            # GPU first; out of video memory (the assistant's model may be there too), the CPU.
            if not (self._start(True) or self._start(False)):
                raise RuntimeError("The vision model didn't start.")

    def stop(self) -> None:
        p, self.proc = self.proc, None
        if p is not None and p.poll() is None:
            p.kill()

    def ask(self, img, prompt: str, max_tokens: int = 200) -> str:
        self.ensure()
        self.last = time.time()
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "PNG")
        url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        body = {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}},
                                                          {"type": "text", "text": prompt}]}],
                "temperature": 0, "max_tokens": max_tokens}
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=300) as r:
            out = json.loads(r.read())
        self.last = time.time()
        return out["choices"][0]["message"].get("content") or ""

    def locate(self, what: str, rect: tuple[int, int, int, int]) -> dict | None:
        """Where `what` is inside rect, as a screen point: {"x", "y", "box", "raw"}; None if not seen."""
        img, sx, sy = fit(grab(rect))
        text = self.ask(img, f'Locate "{what}" in the image. Output its bounding box as JSON: '
                             '[{"bbox_2d": [x1, y1, x2, y2], "label": "..."}]. If it is not visible, output [].')
        box = parse_box(text)
        if box is None:
            return None
        x1, y1, x2, y2 = box
        w, h = img.size
        if not (0 <= x1 < x2 <= w * 1.02 and 0 <= y1 < y2 <= h * 1.02):
            return None
        left, top = rect[0], rect[1]
        screen = (left + x1 * sx, top + y1 * sy, left + x2 * sx, top + y2 * sy)
        return {"x": int((screen[0] + screen[2]) / 2), "y": int((screen[1] + screen[3]) / 2),
                "box": [int(v) for v in screen], "raw": text.strip()[:200]}

    def describe(self, rect: tuple[int, int, int, int], question: str = "Describe what is on this screen.") -> str:
        img, _, _ = fit(grab(rect))
        return self.ask(img, question, max_tokens=300)


_eyes: Eyes | None = None


def eyes() -> Eyes:
    global _eyes
    if _eyes is None:
        _eyes = Eyes()
    return _eyes
