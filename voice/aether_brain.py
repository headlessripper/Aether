"""Aether's built-in agent ("the brain").

Two models, chosen per request:
  * Needle 3 (Cactus, ~35 MB, ~0.1 s): reads every skill's description and picks one call.
    When it is confident and the skill is a quick, self-contained action, that's the answer.
  * LFM2.5-1.2B-Thinking (llama.cpp, ~730 MB): plans, calls skills over several steps,
    reads files and web pages, and writes the answer. Runs on the CPU or GPU the arbiter in
    aether-core picks, and reports its speed back so the arbiter learns.

Skills live in skills/ (see skills/__init__.py). One conversation, kept on disk, is shared by
every way of talking to Aether (Studio, the tray, agents), so it is one assistant.

Protocol: JSON lines.
stdin:  {"op":"ask","id","text","source","voice":bool}   a question; with voice the answer is short and spoken
        {"op":"hear","id","audio":<pcm16 base64>,"rate","final":bool}   speech to text (Whistle)
        {"op":"speak","id","text"} | {"op":"stop_speaking"} | {"op":"voice_warm"}
        {"op":"confirm","id","ok":bool}   the user's answer to a "confirm" event
        {"op":"history"} | {"op":"reset"} | {"op":"quit"}
stdout: ready, route, model, tool, confirm, answer, error, warning, history, heard, audio, speaking
Usage: python aether_brain.py            (stdio worker)
       python aether_brain.py --ask "..."  (one question, events printed; for testing)
"""
from __future__ import annotations

import os

os.environ.setdefault("CACTUS_TELEMETRY", "0")  # never send usage data
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
if (os.path.expanduser("~/.cache/cactus")) and os.path.isdir(os.path.expanduser("~/.cache/cactus/models")):
    os.environ.setdefault("HF_HUB_OFFLINE", "1")  # Needle is already downloaded: no network at start

import ast
import json
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import voice_io  # noqa: E402  (before anything imports onnxruntime: the GPU build goes first when installed)
voice_io.gpu_runtime()
import skills
from skills.aether import send_to_core

HERE = Path(__file__).resolve().parent
LOCAL = Path(os.environ.get("LOCALAPPDATA", HERE)) / "Zashiron" / "Aether"
NEEDLE_CONFIDENT = 0.80
MAX_STEPS = 6
ACT_STEPS = 14  # a task inside an app: look, act, check, repeat
# Clicking and typing in apps is offered only for requests about doing something in an app. A plain
# "write a sentence" must be answered, not typed into whatever window happens to be in front.
ACT_INTENT = re.compile(
    r"\b(click|press|tap|scroll|select|tick|untick|check the box|fill (?:in|out)|type (?:in|into|it|this|that|the)|"
    r"enter (?:the|my|it|this)|in (?:the )?(?:app|window|browser|notepad|word|excel|outlook|chrome|edge|settings|explorer|tab|field|box|form|menu)|"
    r"on (?:the )?(?:screen|button|link|tab|menu)|button|menu|tab\b|toolbar|field|text box|dropdown|"
    r"(?:go|navigate) to|use (?:the )?(?:app|window)|do (?:it|this|that) (?:for me|in))", re.I)
IDLE_UNLOAD_S = 300


def emit(ev: str, **kw) -> None:
    sys.stdout.write(json.dumps({"ev": ev, **kw}, default=str) + "\n")
    sys.stdout.flush()


def find_models() -> Path | None:
    from setup_models import is_ready, models_dir
    root = models_dir()
    return root if is_ready(root) else None


# ---------------------------------------------------------------- the language model server

class LLM:
    """llama.cpp's server for LFM, started on the device the arbiter picks, stopped when idle."""

    VRAM_MB = 1300

    def __init__(self, models: Path):
        self.models = models
        self.model = next((models / "lfm").glob("*.gguf"))
        self.proc: subprocess.Popen | None = None
        self.port = 0
        self.device = ""
        self.warm = False
        self.last_use = time.time()
        self.lock = threading.Lock()
        threading.Thread(target=self._idle_watch, daemon=True).start()

    def _server(self, device: str) -> Path | None:
        exe = self.models / ("llama.cpp-cuda" if device == "gpu" else "llama.cpp") / "llama-server.exe"
        return exe if exe.exists() else None

    def _choose(self) -> str:
        gpu_ok = self._server("gpu") is not None
        answer = _ask_core({"op": "device", "workload": "llm", "vram_mb": self.VRAM_MB, "gpu_runtime": gpu_ok})
        return "gpu" if answer == 2 else "cpu"

    def ensure(self, rechoose: bool = False) -> None:
        """Starts the server if needed. The device is chosen again only at the start of a
        request (`rechoose`), never between the steps of one."""
        with self.lock:
            alive = self.proc is not None and self.proc.poll() is None
            if alive and not rechoose:
                return
            want = self._choose()
            if alive and want == self.device:
                return
            self.stop()
            exe = self._server(want) or self._server("cpu")
            want = "gpu" if "cuda" in str(exe) else "cpu"
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                self.port = s.getsockname()[1]
            threads = max(2, (os.cpu_count() or 4) // 2)
            args = [str(exe), "-m", str(self.model), "--host", "127.0.0.1", "--port", str(self.port), "--jinja",
                    "-c", "8192", "-np", "1", "-cram", "128", "--reasoning-budget", "384", "--no-webui", "-t", str(threads)]
            args += ["-ngl", "99"] if want == "gpu" else ["--no-repack"]
            self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
            _kill_with_us(self.proc)
            self.device, self.warm = want, False
            deadline = time.time() + 60
            while time.time() < deadline:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=1) as r:
                        if b"ok" in r.read():
                            break
                except Exception:
                    time.sleep(0.25)
            emit("model", name=self.model.stem, device=want)

    def chat(self, messages: list, tools: list) -> dict:
        self.ensure()
        self.last_use = time.time()
        body = json.dumps({"messages": messages, "tools": tools, "temperature": 0.05, "top_k": 50,
                           "repeat_penalty": 1.05, "max_tokens": 1200}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/v1/chat/completions", body, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                out = json.loads(r.read())
        except urllib.error.HTTPError as e:
            # The server couldn't parse the model's tool call. Ask again for the raw text and
            # read the call ourselves (calls_in_text), so the step isn't lost.
            detail = e.read().decode("utf-8", "ignore")[:200]
            emit("warning", text=f"model server: {e.code} {detail}")
            # Same prompt, raw output: render it with the server's template and complete it as text,
            # then read the calls ourselves (calls_in_text).
            out = {"choices": [{"message": {"content": self._raw(messages, tools)}}], "timings": {}}
        self.last_use = time.time()
        t = out.get("timings") or {}
        n, ms = t.get("predicted_n", 0), t.get("predicted_ms", 0)
        if n >= 40:
            if self.warm:  # the first request after a start includes warm-up (shader compiles)
                _ask_core({"op": "device_record", "workload": "llm", "device": self.device,
                           "cost": ms / n * 100 / 1000, "weight": min(0.5, n / 1000)})
            self.warm = True
        return out["choices"][0]["message"]

    def _raw(self, messages: list, tools: list) -> str:
        def post(path, payload):
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", json.dumps(payload).encode(), {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=300) as r:
                return json.loads(r.read())
        prompt = post("/apply-template", {"messages": messages, "tools": tools})["prompt"]
        out = post("/completion", {"prompt": prompt, "n_predict": 1200, "temperature": 0.05, "top_k": 50,
                                   "repeat_penalty": 1.05, "special": True})
        return out.get("content", "")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        self.proc = None

    def _idle_watch(self) -> None:
        while True:
            time.sleep(15)
            if self.proc and time.time() - self.last_use > IDLE_UNLOAD_S and not self.lock.locked():
                self.stop()
                emit("model", name=self.model.stem, device="unloaded")


def _ask_core(cmd: dict) -> int:
    """Like send_to_core, but returns the core's numeric answer (0 when it isn't running)."""
    import ctypes
    from ctypes import wintypes
    from skills.aether import _CDS, COPYDATA_COMMAND
    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = wintypes.HWND
    hwnd = user32.FindWindowW("AetherCoreWindow", None)
    if not hwnd:
        return 0
    data = json.dumps(cmd).encode()
    buf = ctypes.create_string_buffer(data, len(data))
    cds = _CDS(COPYDATA_COMMAND, len(data), ctypes.cast(buf, ctypes.c_void_p))
    res = ctypes.c_size_t(0)
    user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    user32.SendMessageTimeoutW(hwnd, 0x004A, 0, ctypes.addressof(cds), 0x0002, 3000, ctypes.byref(res))
    return int(res.value)


def _voice_device() -> str:
    from voice_io import gpu_runtime
    return "gpu" if _ask_core({"op": "device", "workload": "voice", "vram_mb": 700, "gpu_runtime": gpu_runtime()}) == 2 else "cpu"


def _voice_record(device: str, cost: float) -> None:
    _ask_core({"op": "device_record", "workload": "voice", "device": device, "cost": cost, "weight": 0.3})


def _kill_with_us(proc: subprocess.Popen) -> None:
    """Puts the server in a job object so it dies with this process, even on a crash."""
    try:
        import win32api, win32con, win32job
        job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, proc.pid)
        win32job.AssignProcessToJobObject(job, handle)
        _kill_with_us.jobs = getattr(_kill_with_us, "jobs", []) + [job]
    except Exception:
        pass


# ---------------------------------------------------------------- memory: one conversation

class Memory:
    def __init__(self):
        self.db = None
        try:
            LOCAL.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(LOCAL / "conversation.db", check_same_thread=False, timeout=10.0)
            self.db.execute("CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, at REAL, role TEXT, text TEXT, source TEXT, meta TEXT)")
            self.db.commit()
        except Exception as e:
            sys.stderr.write(f"Memory init error: {e}\n")

    def add(self, role: str, text: str, source: str = "", meta: dict | None = None) -> None:
        if not self.db:
            return
        try:
            self.db.execute("INSERT INTO turns (at, role, text, source, meta) VALUES (?,?,?,?,?)",
                            (time.time(), role, str(text or ""), source, json.dumps(meta or {})))
            self.db.commit()
        except Exception as e:
            sys.stderr.write(f"Memory add error: {e}\n")

    def recent(self, n: int = 12) -> list[dict]:
        if not self.db:
            return []
        try:
            rows = self.db.execute("SELECT role, text, source, at, meta FROM turns ORDER BY id DESC LIMIT ?", (n,)).fetchall()
            return [{"role": r or "assistant", "text": str(t or ""), "source": s or "", "at": a or 0.0, "meta": json.loads(m or "{}")} for r, t, s, a, m in reversed(rows)]
        except Exception as e:
            sys.stderr.write(f"Memory recent error: {e}\n")
            return []

    def reset(self) -> None:
        if not self.db:
            return
        try:
            self.db.execute("DELETE FROM turns")
            self.db.commit()
        except Exception as e:
            sys.stderr.write(f"Memory reset error: {e}\n")


# ---------------------------------------------------------------- the agent

THINK = re.compile(r"<think>.*?(</think>|$)", re.S)
PY_CALLS = re.compile(r"(?:<\|tool_call_start\|>)?\s*\[\s*([A-Za-z_]\w*\s*\(.*?\))\s*\]\s*(?:<\|tool_call_end\|>)?", re.S)


REASONING = re.compile(r"^\s*(?:okay|ok|alright|hmm|so|wait|let me|let's see|first,? i|i need to|the user)\b[^.]{0,80}"
                       r"(?:\.|,)[\s\S]*\b(?:the user|user's|i should|i need|let me|maybe|wait)\b", re.I)


def _settings() -> dict:
    try:
        return json.loads((Path(os.environ["APPDATA"]) / "Zashiron/Aether/settings.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def clean(text: str) -> str:
    raw = text or ""
    body = raw
    if "</think>" in body:
        body = body.rsplit("</think>", 1)[1]
    body = THINK.sub("", body)
    body = re.sub(r"<\|tool_call_start\|>.*?<\|tool_call_end\|>", "", body, flags=re.S)
    cleaned = body.replace("</think>", "").strip()
    final = re.search(r"<final_answer>(.*?)(?:</final_answer>|$)", cleaned, flags=re.S | re.I)
    if final and final.group(1).strip():
        cleaned = final.group(1).strip()  # the model wrapped its answer, with reasoning before it
    cleaned = re.sub(r"</?(?:final_answer|answer|response)>", "", cleaned, flags=re.I).strip()
    if "<think>" in raw and "</think>" not in raw:
        return ""  # cut off mid-thought: there's no answer in it
    if REASONING.match(cleaned):
        return ""  # thinking out loud without tags ("Okay, let's see. The user...") isn't an answer
    return cleaned


def calls_in_text(text: str) -> list[dict]:
    """Pythonic calls written in the text, e.g. [set_volume(change=-10)], when the server didn't parse them."""
    found = []
    body = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    for m in PY_CALLS.finditer(body):
        try:
            # Windows paths: "C:\Users" is an invalid escape in Python; forward slashes work everywhere.
            node = ast.parse(re.sub(r"\\(?![\\\"'nt])", "/", m.group(1)).replace("\\\\", "/"), mode="eval").body
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                found.append({"name": node.func.id, "arguments": {k.arg: ast.literal_eval(k.value) for k in node.keywords}})
        except Exception:
            continue
    return found


def system_prompt(history: list[dict] | None = None, voice: bool = False) -> str:
    home = Path.home()
    earlier = ""
    if history:
        lines = [f"- {'User' if h['role'] == 'user' else 'You'}: {h['text'][:300]}" for h in history]
        earlier = ("\nEarlier in this conversation, for context only (answer only the user's newest message; use "
                   "this only if it refers back, e.g. 'it', 'that file', 'louder'):\n" + "\n".join(lines))
    return (
        "You are Aether, the assistant built into this Windows PC. You can act on the PC through tools: "
        "change sound, screen and settings, open apps and files, find files and answer questions from their "
        "contents without opening them, search and read the web, and read text aloud.\n"
        "Use a tool whenever it gives a better answer than memory: the user's files, the PC's state, anything "
        "recent or factual from the web. Chain tools when needed: search_files then read_file, web_search then "
        "read_web_page with a URL from the results. To do something inside an app: look_at_window, then click_control, "
        "type_text or press_keys using what you saw, then look_at_window again to check it worked. read_screen reads "
        "what's on screen. Never invent file names, paths or URLs; if a tool fails or the user stops you, say so plainly. "
        "Write file paths with forward slashes, like C:/Users/name/Documents/file.pdf.\n"
        + ("You are talking out loud with the user: answer in one to three short spoken sentences. No lists, "
           "headings or markdown; say file names, never full paths or URLs.\n" if voice else
           "Answer in a few short, plain sentences that sound natural read aloud. Mention which file or website an "
           "answer came from.\n") +
        f"Now: {datetime.now():%A %d %B %Y, %H:%M}. The user's folders: {home / 'Documents'}, {home / 'Downloads'}, "
        f"{home / 'Desktop'}, {home / 'Pictures'}." + earlier
    )


class Brain:
    def __init__(self):
        self.skills = skills.load()
        self.schemas = [s.schema for s in self.skills.values()]
        self.tools = [{"type": "function", "function": {k: v for k, v in s.items() if k != "triggers"}} for s in self.schemas]
        self.memory = Memory()
        self.ltm = None  # long-term memory (memory.py), unless turned off in Studio
        if _settings().get("assistant_memory", True):
            try:
                import memory as _memory
                self.ltm = _memory.LongTermMemory()
                threading.Thread(target=self.ltm.prune, daemon=True).start()
            except Exception as e:
                sys.stderr.write(f"long-term memory off: {e}\n")
        models = find_models()
        self.llm = LLM(models) if models else None
        self.needle = None
        self._pending: dict[str, tuple[threading.Event, list]] = {}
        self.current = ""  # id of the request being answered, for confirmations
        skills.ask_user = self.ask_user
        from voice_io import Ears, Mouth
        self.ears = Ears()
        self.mouth = Mouth(emit, _voice_device, _voice_record)
        self.session = None  # voice mode (voice_session.VoiceSession) while it's open
        try:
            import cactus
            self.needle = cactus.Cactus(tools=json.dumps(self.schemas), stateless=True, auto_date=False)
        except Exception as e:
            emit("warning", text=f"Needle unavailable: {e}")

    def ask_user(self, question: str) -> bool:
        """Asks the user (Studio buttons, or a spoken yes/no in voice mode); no answer in 2 minutes is no."""
        cid = f"{self.current}:{len(self._pending)}"
        ev, out = threading.Event(), []
        self._pending[cid] = (ev, out)
        emit("confirm", id=self.current, cid=cid, text=question)
        if self.session is not None and self.session.running:  # voice mode: ask out loud; "yes"/"no" answers
            self.session.say(question)
            self.mouth.speak(f"c{cid}", question)
        ev.wait(120)
        self._pending.pop(cid, None)
        return bool(out and out[0])

    def reword(self, text: str, how: str) -> str:
        """Dictation's "polish that" / "make that more formal": the model rewords text you dictated.
        Only on request; the result must keep every name, number and fact, and "undo" restores the original."""
        if self.llm is None:
            raise RuntimeError("the assistant's model isn't installed")
        style = {"polished": "clear and correct: fix grammar, punctuation and awkward phrasing"}.get(how, f"more {how}")
        msg = self.llm.chat([
            {"role": "system", "content": "You reword text the user dictated. Make it " + style + ". Keep the meaning, "
             "every name, number, date and fact, and the same language. Add nothing new. Reply with only the "
             "reworded text: no quotes, no explanation."},
            {"role": "user", "content": text},
        ], [])
        out = clean(msg.get("content") or "")
        out = out.strip().strip('"“”').strip()
        # Never accept a rewrite that dropped a number or a name: that's a changed fact, not a polish.
        must = set(re.findall(r"\d[\d.,:]*|\b[A-Z][a-z]+\b", text)) - {text.split()[0] if text.split() else ""}
        missing = [m for m in must if m not in out]
        if not out or missing:
            raise RuntimeError(f"the rewording changed {', '.join(missing[:3]) or 'the text'}, so I kept yours")
        return out

    def answer_confirm(self, cid: str, ok: bool) -> None:
        for key, (ev, out) in list(self._pending.items()):
            if not cid or key == cid:
                out.append(ok)
                ev.set()

    def run_skill(self, name: str, args: dict) -> dict:
        sk = self.skills.get(name)
        if sk is None:
            return {"error": f"There is no tool called {name}."}
        try:
            out = sk.call(args or {})
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        return out if isinstance(out, dict) else {"result": out}

    def ask(self, text: str, rid: str = "", source: str = "studio", voice: bool = False) -> str:
        answer = self._ask(text, rid, source, voice)
        if voice and answer:
            if self.session is not None and self.session.running:
                self.session.say(answer)
            self.mouth.speak(rid, answer)
        else:
            if self.session is not None:
                self.session.answered()
            # A typed question gets a spoken answer too, unless that's turned off ("Speak answers" in the chat).
            if answer and source == "studio" and _settings().get("speak_answers", True):
                self.mouth.speak(rid, answer)
        return answer

    def _memory_command(self, text: str) -> str:
        import memory as _memory
        t = text.strip()
        m = _memory.REMEMBER.match(t)
        if m:
            what = m.group("what").strip().rstrip(".")
            self.ltm.add(what[0].upper() + what[1:] + ".", "note", "user")
            return "Got it, I'll remember that."
        m = re.match(r"^\s*(?:please\s+)?forget\s+(?:that|about|what i said about)?\s*(?P<what>.{3,})$", t, re.I)
        if m and not re.match(r"^\s*forget it\b", t, re.I):
            gone = self.ltm.forget_matching(m.group("what"))
            return f"Forgotten: “{gone[0]}”" if gone else "I don't have anything like that in my memory."
        if re.search(r"\bwhat do you (?:remember|know) about me\b|\bwhat have i told you\b", t, re.I):
            items = [x for x in self.ltm.all() if x["kind"] in ("note", "about_you")][:8]
            if not items:
                return "Nothing yet. Tell me things like “remember that my sister is called Priya”."
            return "Here's what I remember: " + " ".join(x["text"] for x in items) + " You can delete any of it in Aether Studio."
        return ""

    def _ask(self, text: str, rid: str, source: str, voice: bool) -> str:
        t0 = time.time()
        self.current = rid
        # Recent turns give context ("make it louder"), but only from this sitting, and few:
        # a small model follows stale requests if it sees too many.
        recent = [h for h in self.memory.recent(8) if time.time() - h["at"] < 15 * 60]
        history = []
        for i, h in enumerate(recent):  # only questions that got an answer, with that answer
            if h["role"] == "user" and i + 1 < len(recent) and recent[i + 1]["role"] == "assistant":
                history += [h, recent[i + 1]]
        history = history[-4:]
        self.memory.add("user", text, source)

        # 0. Long-term memory: "remember that…", "forget…", "what do you remember about me?" need no model.
        if self.ltm is not None:
            quick = self._memory_command(text)
            if quick:
                self.memory.add("assistant", quick, source, {"by": "memory"})
                emit("answer", id=rid, text=quick, by="memory", ms=round((time.time() - t0) * 1000))
                return quick

        # 1. Needle: one confident call to a quick skill is the whole job.
        if self.needle is not None:
            try:
                r = self.needle.complete(text)
                calls = r.get("function_calls") or []
                conf = r.get("confidence") or 0.0
                if (r.get("type") == "call" and len(calls) == 1 and conf >= NEEDLE_CONFIDENT
                        and self.skills.get(calls[0]["name"]) and self.skills[calls[0]["name"]].quick):
                    c = calls[0]
                    emit("route", id=rid, by="needle", confidence=round(conf, 2), ms=round((time.time() - t0) * 1000))
                    result = self.run_skill(c["name"], c.get("arguments") or {})
                    emit("tool", id=rid, name=c["name"], args=c.get("arguments"), result=result)
                    if "error" not in result:
                        answer = result.get("message") or "Done."
                        self.memory.add("assistant", answer, source, {"tools": [c["name"]], "by": "needle"})
                        emit("answer", id=rid, text=answer, by="needle", ms=round((time.time() - t0) * 1000))
                        return answer
            except Exception as e:
                emit("warning", id=rid, text=f"Needle failed: {e}")

        # 2. LFM: reason, call skills over several steps, answer.
        if self.llm is None:
            answer = "I'm still downloading my reasoning model, so for now I can only do simple commands. Aether Studio shows the progress."
            emit("answer", id=rid, text=answer, by="none")
            return answer
        emit("route", id=rid, by="lfm", ms=round((time.time() - t0) * 1000))
        self.llm.ensure(rechoose=True)
        # Using apps (click/type) is off unless turned on: without sight of the screen, a small model can
        # act in the wrong place. Agents get it through their own MCP "act" scope instead.
        acting = (bool(ACT_INTENT.search(text)) and bool(_settings().get("assistant_can_act", False))) or source.startswith("agent")
        tools = self.tools if acting else [t for t in self.tools if self.skills[t["function"]["name"]].risk != "act"]
        prompt = system_prompt(history, voice)
        if self.ltm is not None:
            try:
                import memory as _memory
                hits = self.ltm.recall(text, k=3)
                if hits:
                    prompt += _memory.for_prompt(hits)
                    emit("recalled", id=rid, items=[{"id": h.id, "text": h.text, "score": h.score} for h in hits])
            except Exception as e:
                emit("warning", id=rid, text=f"memory recall failed: {e}")
        if acting:
            prompt += ("\nThis is a task inside an app. Work in a loop: look_at_window, do one action (click_control, "
                       "type_text, press_keys, scroll_window), then read its 'after' check. If 'changed' is false or it went "
                       "wrong, look again and try another way; after two failed tries, stop and tell the user what you saw. "
                       "Never guess control numbers: use the ones from your latest look_at_window. The user can press Esc "
                       "or move the mouse to stop you; if that happens, stop and say so.")
        messages = [{"role": "system", "content": prompt}]
        messages.append({"role": "user", "content": text})
        used = []
        answer = ""
        retried = False
        for _step in range(ACT_STEPS if acting else MAX_STEPS):
            msg = self.llm.chat(messages, tools)
            content = msg.get("content") or ""
            calls = [{"name": c["function"]["name"], "arguments": _json(c["function"].get("arguments")), "id": c.get("id", "")}
                     for c in (msg.get("tool_calls") or [])]
            allowed = {t["function"]["name"] for t in tools}
            calls = [c for c in calls if c["name"] in allowed]
            if not calls:
                calls = [dict(c, id=f"call{_step}{i}") for i, c in enumerate(calls_in_text(content)) if c["name"] in allowed]
            if not calls:
                answer = clean(content)
                if not answer and not retried:  # it only thought: ask once more for the answer itself
                    retried = True
                    messages.append({"role": "assistant", "content": "(thinking)"})
                    messages.append({"role": "user", "content": "Now give your answer to my request in one to three plain "
                                     "sentences, using what the tools returned. No reasoning."})
                    tools = []
                    continue
                break
            messages.append({"role": "assistant", "content": "",
                             "tool_calls": [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}} for c in calls]})
            stopped = False
            for c in calls:
                result = self.run_skill(c["name"], c["arguments"])
                stopped = stopped or bool(result.get("stopped"))
                used.append(c["name"])
                emit("tool", id=rid, name=c["name"], args=c["arguments"], result=_short(result))
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(_short(result), default=str)})
            if stopped:  # the user pressed Esc or took the mouse: hand the PC back, don't carry on
                answer = "Stopped. The PC is yours."
                break
        if not answer:
            answer = "I couldn't finish that. Try asking in a different way."
        self.memory.add("assistant", answer, source, {"tools": used, "by": "lfm"})
        if self.ltm is not None and not source.startswith("agent"):
            threading.Thread(target=self.ltm.observe, args=(text, answer, source), daemon=True).start()
        emit("answer", id=rid, text=answer, by="lfm", device=self.llm.device, tools=used, ms=round((time.time() - t0) * 1000))
        return answer


def _json(s) -> dict:
    if isinstance(s, dict):
        return s
    try:
        return json.loads(s or "{}")
    except Exception:
        return {}


def _short(result: dict, limit: int = 6000) -> dict:
    """Keeps tool results small enough for the model's context."""
    text = json.dumps(result, default=str)
    if len(text) <= limit:
        return result
    return {"truncated": True, "data": text[:limit]}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    if len(sys.argv) >= 3 and sys.argv[1] == "--ask":
        b = Brain()
        b.ask(" ".join(sys.argv[2:]), "cli", "cli")
        if b.llm:
            b.llm.stop()
        return
    brain = Brain()
    emit("ready", skills=list(brain.skills), needle=brain.needle is not None, llm=brain.llm is not None)
    # Questions run one at a time on their own thread; hearing, speaking, stopping and
    # confirmations are answered at once, even while a question is being worked on.
    import queue
    asks: queue.Queue = queue.Queue()

    def answer_questions():
        while True:
            cmd = asks.get()
            if cmd is None:
                return
            try:
                brain.ask(cmd.get("text", ""), cmd.get("id", ""), cmd.get("source", "studio"), bool(cmd.get("voice")))
            except Exception as e:
                emit("error", id=cmd.get("id", ""), text=f"{type(e).__name__}: {e}")
    threading.Thread(target=answer_questions, daemon=True).start()

    hearing = threading.Lock()

    def hear(cmd):
        if not cmd.get("final") and not hearing.acquire(blocking=False):
            return  # a live caption is still being made; skip this one
        if cmd.get("final"):
            hearing.acquire()
        try:
            from voice_io import pcm16_to_float
            r = brain.ears.transcribe(pcm16_to_float(cmd.get("audio", ""), int(cmd.get("rate", 16000))))
            emit("heard", id=cmd.get("id", ""), text=r["text"], ms=r["ms"], final=bool(cmd.get("final")))
        except Exception as e:
            emit("heard", id=cmd.get("id", ""), text="", final=bool(cmd.get("final")), error=f"{type(e).__name__}: {e}")
        finally:
            hearing.release()

    for line in sys.stdin:
        try:
            cmd = json.loads(line)
        except Exception:
            continue
        op = cmd.get("op")
        if op == "ask":
            asks.put(cmd)
        elif op == "hear":
            threading.Thread(target=hear, args=(cmd,), daemon=True).start()
        elif op == "speak":
            brain.mouth.speak(cmd.get("id", ""), cmd.get("text", ""), cmd.get("voice", ""))
        elif op == "stop_speaking":
            brain.mouth.stop()
            if brain.session is not None:
                brain.session.stop_speaking()
        elif op == "voice_start":
            if brain.session is None:
                from voice_session import VoiceSession

                def heard(text, brain=brain):
                    if brain._pending:  # an answer to "Should I…?"
                        yes = re.match(r"(yes|yeah|yep|sure|ok(ay)?|do it|go ahead|please do|confirm)\b", text, re.I)
                        no = re.match(r"(no|nope|don'?t|stop|cancel|never ?mind)\b", text, re.I)
                        if yes or no:
                            brain.answer_confirm("", bool(yes))
                            return
                    asks.put({"op": "ask", "id": f"v{int(time.time() * 1000)}", "text": text, "source": "voice", "voice": True})
                intent = None
                if brain.needle is not None:  # the voice router's small model: Needle's embeddings
                    try:
                        from intent import IntentModel
                        intent = IntentModel(brain.needle)
                        intent.train()
                    except Exception as e:
                        emit("warning", text=f"Voice intent model unavailable, using rules: {e}")
                        intent = None
                brain.session = VoiceSession(emit, brain.ears, heard, intent, polisher=brain.reword)
                brain.mouth.sink = lambda sid, audio, sr: brain.session.play(sid, audio, sr)
            mode, first = cmd.get("mode", "smart"), (cmd.get("ask") or "").strip()

            def begin(mode=mode, first=first):
                brain.ears.warm()
                brain.session.start()
                brain.session.set_mode(mode)  # "dictate" / "talk" only lean the one voice mode
                if first:  # "Hey Aether, <request>": answer it straight away
                    brain.session.state(heard=first, phase="thinking")
                    asks.put({"op": "ask", "id": f"v{int(time.time() * 1000)}", "text": first, "source": "voice", "voice": True})
                brain.mouth.warm()
            threading.Thread(target=begin, daemon=True).start()
        elif op == "voice_mode":
            if brain.session is not None:
                brain.session.set_mode(cmd.get("mode", ""))
        elif op == "voice_stop":
            brain.mouth.stop()
            if brain.session is not None:
                brain.session.stop()
            brain.answer_confirm("", False)
        elif op == "voice_mute":
            if brain.session is not None:
                brain.session.set_muted(bool(cmd.get("muted")))
        elif op == "voice_send_now":
            if brain.session is not None:
                brain.session.send_now()
        elif op == "voice_warm":
            threading.Thread(target=lambda: (brain.ears.warm(), brain.mouth.warm(), emit("voice_ready")), daemon=True).start()
        elif op == "confirm":
            brain.answer_confirm(cmd.get("cid", ""), bool(cmd.get("ok")))
        elif op == "history":
            emit("history", turns=brain.memory.recent(int(cmd.get("n", 40))))
        elif op == "memories":
            emit("memories", items=brain.ltm.all() if brain.ltm else [], enabled=brain.ltm is not None)
        elif op == "memory_delete" and brain.ltm:
            brain.ltm.delete(int(cmd.get("mid", 0)))
            emit("memories", items=brain.ltm.all(), enabled=True)
        elif op == "memory_clear" and brain.ltm:
            brain.ltm.clear()
            emit("memories", items=[], enabled=True)
        elif op == "reset":
            brain.memory.reset()
            emit("history", turns=[])
        elif op == "quit":
            break
    asks.put(None)
    if brain.llm:
        brain.llm.stop()


if __name__ == "__main__":
    main()
