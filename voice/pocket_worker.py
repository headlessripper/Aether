"""Pocket TTS worker: a JSON-lines server on stdin/stdout, run with models/pocket-venv's python so
torch stays out of Aether's main venv. One request per line, one or more replies per line.

  {"op":"ping"}                               -> {"ok":true,"op":"ping","loaded":bool,"cloning":bool|null}
  {"op":"voices"}                             -> {"ok":true,"voices":[preset names],"cloned":[ids]}
  {"op":"say","text":..,"voice":..}           -> {"ok":true,"chunk":i,"sample_rate":sr,"audio":b64 f32 LE}
                                                 ... then {"ok":true,"done":true,"chunks":n,"seconds":s}
  {"op":"clone","wav":path,"id":..,"name":..} -> {"ok":true,"id":..,"path":..}  (a .safetensors voice state
                                                 + .json in the voices folder), or {"ok":false,"error":..}
  {"op":"cancel"}                            -> stops the say in progress (it still ends with "done")
  {"op":"load"}                              -> loads the model now (replies like ping)
  {"op":"quit"}

Every reply echoes the request's "rid" when given. "voice" is a preset (e.g. "alba") or a cloned id
(file pocket-<id>.safetensors in the voices folder). Model and voice states stay cached.
Logs go to stderr; stdout carries only JSON lines."""
from __future__ import annotations

import base64
import datetime as _dt
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

_OUT = sys.stdout
sys.stdout = sys.stderr          # anything a library prints must not corrupt the protocol


def _private_stdin():
    """Requests arrive on a private copy of the stdin pipe; fd 0 is pointed at NUL. On Windows a
    thread blocked reading a synchronous pipe stalls every other call that touches that handle
    (GetFileType and friends), and loading torch in the job thread does, so it would hang."""
    fd = os.dup(0)
    nul = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nul, 0)
    os.close(nul)
    sys.stdin = open(os.devnull, "r")
    return os.fdopen(fd, "r", encoding="utf-8", errors="replace")
_out_lock = threading.Lock()

GATED_ERROR = "cloning needs access to kyutai/pocket-tts (accept the terms on Hugging Face)"
_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def voices_folder() -> Path:
    env = os.environ.get("OPENVOX_CUSTOM_VOICES")
    if env:
        return Path(env)
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Zashiron" / "Aether" / "voices"


def send(obj: dict) -> None:
    line = json.dumps(obj, separators=(",", ":"))
    with _out_lock:
        _OUT.write(line + "\n")
        _OUT.flush()


def _patch_tokenizers() -> None:
    """tokenizers 1.0 split Tokenizer (an editable spec) from CompiledTokenizer (encode/decode);
    pocket-tts 4.0.1 still calls the old API. Wrap so both work."""
    import tokenizers
    if hasattr(tokenizers.Tokenizer, "get_vocab_size"):
        return

    class _Compat:
        def __init__(self, spec):
            self._spec = spec
            self._c = spec.compile()

        @classmethod
        def from_file(cls, path):
            return cls(tokenizers.Tokenizer.from_file(path))

        @classmethod
        def from_str(cls, s):
            return cls(tokenizers.Tokenizer.from_str(s))

        def get_vocab_size(self, *a, **k):
            return self._c.get_vocab_size(*a, **k)

        def encode(self, text, *a, **k):
            return self._c.encode(text, *a, **k)

        def decode(self, ids, *a, **k):
            return self._c.decode(ids, *a, **k)

        def to_str(self, *a, **k):
            return self._spec.to_str(*a, **k)

    import types
    from pocket_tts.modules import text_conditioner
    shim = types.SimpleNamespace(Tokenizer=_Compat)
    text_conditioner.tokenizers = shim


class Worker:
    def __init__(self) -> None:
        self.model = None
        self.states: dict[str, object] = {}
        self.load_seconds = None
        self.stop_event = threading.Event()
        self.current_rid = None
        self.cancelled: set = set()   # rids cancelled before their job started
        self._lock = threading.Lock()

    # -- model ------------------------------------------------------------------------------
    def ensure_model(self):
        if self.model is not None:
            return self.model
        import torch
        t = time.perf_counter()
        from pocket_tts import TTSModel   # its import pins torch to 1 thread; override after
        _patch_tokenizers()
        torch.set_num_threads(int(os.environ.get("POCKET_THREADS", "4")))
        self.model = TTSModel.load_model(language=os.environ.get("POCKET_LANGUAGE") or None,
                                         quantize=os.environ.get("POCKET_QUANTIZE", "1") == "1")
        self.load_seconds = round(time.perf_counter() - t, 2)
        return self.model

    def presets(self) -> list[str]:
        from pocket_tts.utils.utils import _ORIGINS_OF_PREDEFINED_VOICES
        return sorted(_ORIGINS_OF_PREDEFINED_VOICES)

    def cloned(self) -> list[str]:
        d = voices_folder()
        if not d.is_dir():
            return []
        return sorted(p.stem[len("pocket-"):] for p in d.glob("pocket-*.safetensors"))

    def state_for(self, voice: str):
        st = self.states.get(voice)
        if st is not None:
            return st
        m = self.ensure_model()
        if voice in self.presets():
            st = m.get_state_for_audio_prompt(voice)
        else:
            if not _ID_RE.match(voice or ""):
                raise ValueError(f"unknown Pocket voice {voice!r}")
            p = voices_folder() / f"pocket-{voice}.safetensors"
            if not p.is_file():
                raise ValueError(f"unknown Pocket voice {voice!r}")
            st = m.get_state_for_audio_prompt(p)
        self.states[voice] = st
        return st

    # -- ops --------------------------------------------------------------------------------
    def op_ping(self, req):
        cl = None if self.model is None else bool(self.model.has_voice_cloning)
        return {"ok": True, "op": "ping", "loaded": self.model is not None, "cloning": cl,
                "load_seconds": self.load_seconds}

    def op_voices(self, req):
        return {"ok": True, "voices": self.presets(), "cloned": self.cloned()}

    def op_load(self, req):
        self.ensure_model()
        return self.op_ping(req)

    def op_say(self, req):
        import numpy as np
        text = (req.get("text") or "").strip()
        if not text:
            raise ValueError("text must be a non-empty string")
        voice = req.get("voice") or "alba"
        m = self.ensure_model()
        st = self.state_for(voice)
        sr = int(m.sample_rate)
        rid = req.get("rid")
        n = 0
        total = 0
        # generate_audio_stream yields decoded frames (~80 ms each); batch them into ~0.5 s
        # pieces so the pipe isn't flooded but playback can still start early.
        buf = []
        buf_len = 0
        flush_at = int(sr * float(req.get("chunk_seconds", 0.5)))

        def flush():
            nonlocal n, buf, buf_len
            if not buf:
                return
            a = np.concatenate(buf).astype("<f4", copy=False)
            send({"ok": True, "rid": rid, "chunk": n, "sample_rate": sr,
                  "audio": base64.b64encode(a.tobytes()).decode("ascii")})
            n += 1
            buf, buf_len = [], 0

        stop = self.stop_event = threading.Event()
        self.current_rid = rid
        if rid is not None and rid in self.cancelled:
            self.cancelled.discard(rid)
            stop.set()
        for ch in m.generate_audio_stream(st, text, copy_state=True, stop=stop):
            a = ch.detach().cpu().numpy().reshape(-1)
            buf.append(a)
            buf_len += a.size
            total += a.size
            if buf_len >= flush_at:
                flush()
            if stop.is_set():
                break
        if not stop.is_set():
            flush()
        return {"ok": True, "rid": rid, "done": True, "chunks": n, "sample_rate": sr,
                "seconds": round(total / sr, 3), "cancelled": stop.is_set()}

    def op_clone(self, req):
        wav = req.get("wav")
        vid = req.get("id") or ""
        if not _ID_RE.match(vid):
            raise ValueError("id must be 1-64 letters, digits, '_' or '-'")
        if not wav or not os.path.isfile(wav):
            raise ValueError(f"reference audio not found: {wav}")
        m = self.ensure_model()
        if not m.has_voice_cloning:
            raise PermissionError(GATED_ERROR)
        from pocket_tts import export_model_state
        try:
            st = m.get_state_for_audio_prompt(Path(wav), truncate=True)
        except ValueError as e:
            if "voice cloning" in str(e):
                raise PermissionError(GATED_ERROR) from None
            raise
        d = voices_folder()
        d.mkdir(parents=True, exist_ok=True)
        dest = d / f"pocket-{vid}.safetensors"
        tmp = dest.with_suffix(".safetensors.part")
        export_model_state(st, str(tmp))
        os.replace(tmp, dest)
        secs = None
        try:
            import wave
            with wave.open(wav, "rb") as wf:
                secs = round(wf.getnframes() / wf.getframerate(), 2)
        except Exception:
            try:
                import soundfile as sf
                info = sf.info(wav)
                secs = round(info.frames / info.samplerate, 2)
            except Exception:
                pass
        meta = {"name": req.get("name") or vid, "engine": "pocket",
                "created": _dt.datetime.now().isoformat(timespec="seconds"),
                "source_seconds": secs, "source": os.path.basename(wav)}
        (d / f"pocket-{vid}.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        self.states[vid] = st
        return {"ok": True, "id": vid, "path": str(dest), **meta}

    def handle(self, req: dict):
        op = req.get("op")
        fn = getattr(self, f"op_{op}", None) if isinstance(op, str) else None
        if fn is None:
            raise ValueError(f"unknown op {op!r}")
        with self._lock:
            return fn(req)


def main() -> int:
    import queue
    requests = _private_stdin()
    w = Worker()
    jobs: "queue.Queue[dict | None]" = queue.Queue()

    def run_jobs():
        while True:
            req = jobs.get()
            if req is None:
                return
            rid = req.get("rid")
            try:
                reply = w.handle(req)
            except Exception as e:  # report, keep serving
                reply = {"ok": False, "error": str(e) or type(e).__name__, "kind": type(e).__name__}
            if rid is not None:
                reply.setdefault("rid", rid)
            send(reply)

    runner = threading.Thread(target=run_jobs, name="pocket-jobs", daemon=True)
    runner.start()
    send({"ok": True, "ready": True, "pid": os.getpid()})
    for line in requests:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as e:
            send({"ok": False, "error": f"bad request: {e}"})
            continue
        op = req.get("op")
        if op == "cancel":          # stop that say (or the current one); it still replies "done"
            rid = req.get("rid")
            if rid is None or rid == w.current_rid:
                w.stop_event.set()
            else:
                w.cancelled.add(rid)
            continue
        if op == "quit":
            break
        jobs.put(req)
    jobs.put(None)
    w.stop_event.set()
    runner.join(timeout=10)
    send({"ok": True, "bye": True})
    return 0


if __name__ == "__main__":
    sys.exit(main())
