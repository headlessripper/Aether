"""Aether's own browser: Microsoft Edge (built into Windows), headless, with its own profile.

It renders pages like any browser (JavaScript, consent pages, redirects), so the agent can
search and read the web without an API key. It never fills forms, signs in or solves
"are you a robot" checks; when a site asks for one, the agent says so.

Driven over the DevTools protocol on a local pipe-like port bound to 127.0.0.1. Started on
first use, closed after two idle minutes, killed with Aether.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

PROFILE = Path(os.environ.get("LOCALAPPDATA", ".")) / "Zashiron" / "Aether" / "browser"
IDLE_S = 120

EXTRACT_TEXT = r"""
(() => {
  const pick = document.querySelector('article, main, [role=main]') || document.body;
  const clone = pick.cloneNode(true);
  clone.querySelectorAll('script,style,noscript,nav,header,footer,aside,form,svg,iframe,[aria-hidden=true]').forEach(e => e.remove());
  return JSON.stringify({title: document.title, url: location.href, text: clone.innerText});
})()
"""

CHALLENGE_WORDS = ("captcha", "are you a robot", "verify you are human", "unusual traffic", "confirm this search was made by a human")


def _edge() -> str | None:
    for p in [shutil.which("msedge"),
              os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
              os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe")]:
        if p and os.path.exists(p):
            return p
    return None


class Browser:
    _instance: "Browser | None" = None
    _lock = threading.Lock()

    def __init__(self):
        exe = _edge()
        if not exe:
            raise RuntimeError("Microsoft Edge isn't installed.")
        PROFILE.mkdir(parents=True, exist_ok=True)
        port_file = PROFILE / "DevToolsActivePort"
        port_file.unlink(missing_ok=True)
        self.proc = subprocess.Popen(
            [exe, "--headless=new", "--remote-debugging-port=0", "--remote-debugging-address=127.0.0.1",
             f"--user-data-dir={PROFILE}", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
             "--disable-sync", "--disable-background-networking", "--mute-audio", "--window-size=1280,900", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
        try:
            from aether_brain import _kill_with_us
            _kill_with_us(self.proc)
        except Exception:
            pass
        deadline = time.time() + 15
        while not port_file.exists() and time.time() < deadline:
            time.sleep(0.1)
        if not port_file.exists():
            raise RuntimeError("The browser didn't start.")
        self.port = int(port_file.read_text().splitlines()[0])
        self.last_use = time.time()
        threading.Thread(target=self._idle, daemon=True).start()

    def alive(self) -> bool:
        # Edge's launcher process may exit while the browser keeps running, so ask the browser.
        try:
            self._http("/json/version")
            return True
        except Exception:
            return False

    @classmethod
    def get(cls) -> "Browser":
        with cls._lock:
            if cls._instance is None or not cls._instance.alive():
                cls._instance = Browser()
            cls._instance.last_use = time.time()
            return cls._instance

    def _idle(self):
        while Browser._instance is self:
            time.sleep(10)
            if time.time() - self.last_use > IDLE_S:
                self.close()

    def close(self):
        try:
            import websocket
            ver = self._http("/json/version")
            ws = websocket.create_connection(ver["webSocketDebuggerUrl"], timeout=5, suppress_origin=True)
            ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
            ws.close()
        except Exception:
            pass
        if self.proc.poll() is None:
            self.proc.terminate()
        if Browser._instance is self:
            Browser._instance = None

    def _http(self, path: str, method: str = "GET") -> dict:
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read() or b"{}")

    def page(self, url: str, script: str = EXTRACT_TEXT, wait_s: float = 12.0, settle_s: float = 0.6):
        """Opens `url` in a new tab, waits for it to load, runs `script`, closes the tab."""
        import websocket
        self.last_use = time.time()
        tab = self._http("/json/new?about:blank", "PUT")
        ws = websocket.create_connection(tab["webSocketDebuggerUrl"], timeout=wait_s + 5, suppress_origin=True)
        n = [0]

        def call(method, **params):
            n[0] += 1
            ws.send(json.dumps({"id": n[0], "method": method, "params": params}))
            while True:
                msg = json.loads(ws.recv())
                if msg.get("id") == n[0]:
                    return msg.get("result", {})

        try:
            call("Page.enable")
            call("Page.navigate", url=url)
            deadline = time.time() + wait_s
            while time.time() < deadline:
                state = call("Runtime.evaluate", expression="document.readyState", returnByValue=True)
                if state.get("result", {}).get("value") == "complete":
                    break
                time.sleep(0.15)
            time.sleep(settle_s)  # let scripts fill the page
            res = call("Runtime.evaluate", expression=script, returnByValue=True, awaitPromise=True)
            value = res.get("result", {}).get("value")
            return json.loads(value) if isinstance(value, str) else value
        finally:
            try:
                ws.close()
                self._http(f"/json/close/{tab['id']}")
            except Exception:
                pass
            self.last_use = time.time()


def is_challenge(text: str) -> bool:
    low = (text or "")[:3000].lower()
    return any(w in low for w in CHALLENGE_WORDS)
