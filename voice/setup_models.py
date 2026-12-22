"""First-run setup: downloads what Aether's agent needs, once, then never again.

  * Needle 3 (Cactus)              ~35 MB   the fast router model
  * LFM2.5-1.2B-Thinking Q4_K_M    731 MB   the reasoning model
  * llama.cpp server, CPU build     26 MB   runs LFM on the processor
  * llama.cpp server, CUDA build  ~625 MB   runs LFM on an NVIDIA GPU (only when one is present;
                                            CUDA 13.5 for drivers 580+, else CUDA 12.4)

Every file is pinned to a release and checked against its SHA-256 before use. Downloads
resume after an interruption. Progress goes to stdout as JSON lines and to setup.json, which
Aether Studio shows. Run: python setup_models.py [--dir PATH]
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

LOCAL = Path(os.environ.get("LOCALAPPDATA", ".")) / "Zashiron" / "Aether"
LLAMA_TAG = "b13435"
GH = f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_TAG}/"

LFM = {"name": "LFM2.5-1.2B-Thinking-Q4_K_M.gguf", "dir": "lfm", "size": 730899072,
       "url": "https://huggingface.co/LiquidAI/LFM2.5-1.2B-Thinking-GGUF/resolve/main/LFM2.5-1.2B-Thinking-Q4_K_M.gguf",
       "sha256": "4a1e1824f71091f368137b6966094461019f6af3a5aadd96033bee59fc9eaeea"}
LLAMA_CPU = [{"name": f"llama-{LLAMA_TAG}-bin-win-cpu-x64.zip", "dir": "llama.cpp", "size": 27614131,
              "sha256": "370cb8d2d0c1735a5fb83eec6d4a6916f39566b9fbb864baee9f0d409b47189c"}]
LLAMA_CUDA = {
    "13.5": [{"name": f"llama-{LLAMA_TAG}-bin-win-cuda-13.5-x64.zip", "dir": "llama.cpp-cuda", "size": 230106910,
              "sha256": "87fbc108d57e6aad439463efa6d1753702eae45fecbca133616247e5b6737dde"},
             {"name": "cudart-llama-bin-win-cuda-13.5-x64.zip", "dir": "llama.cpp-cuda", "size": 426314199,
              "sha256": "c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba"}],
    "12.4": [{"name": f"llama-{LLAMA_TAG}-bin-win-cuda-12.4-x64.zip", "dir": "llama.cpp-cuda", "size": 390527720,
              "sha256": "e40bfae9707afcbc0fb2568e51aa475be055bee84f2c80c09da86b1fc11c59a5"},
             {"name": "cudart-llama-bin-win-cuda-12.4-x64.zip", "dir": "llama.cpp-cuda", "size": 391443627,
              "sha256": "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6"}],
}

# Optional: the voice on an NVIDIA GPU (Studio > Performance). onnxruntime's CUDA 13 build and
# cuDNN (cuFFT, cuRAND and NVRTC aren't used); the CUDA runtime and cuBLAS come from llama.cpp-cuda above. About 565 MB to download,
# 440 MB on disk. Only with the CUDA 13 build (driver 580 or newer).
PYPI = "https://files.pythonhosted.org/packages/"
VOICE_GPU = [
    {"name": "onnxruntime_gpu-1.32.0-cp311-cp311-win_amd64.whl", "dir": "voice-gpu", "size": 157763810,
     "url": PYPI + "0d/eb/a133a6be3066f7ab659a4d4aec6a4a362e53379de91e08bb7b6d697600b1/onnxruntime_gpu-1.32.0-cp311-cp311-win_amd64.whl",
     "sha256": "eb141a4b6f49f76af1d0a7bcbc3ef7d55b63a8bcdb6ed0816765e1c20449a5f5", "take": ["onnxruntime/"], "skip": ["tensorrt"]},
    {"name": "nvidia_cudnn_cu13-9.29.0.40-py3-none-win_amd64.whl", "dir": "voice-gpu", "size": 408467699,
     "url": PYPI + "72/1f/be49a32a69014d8fb1d11542928deb9bb23c187c8164a3b4d091d33986a4/nvidia_cudnn_cu13-9.29.0.40-py3-none-win_amd64.whl",
     "sha256": "62d58751d449331dd064c94935a8c89b39c8812b27c10b793e1c457f7a87b0c5", "flat_to": "cudnn",
     # All of cuDNN's DLLs: on Turing GPUs (T1200) cuDNN's frontend also loads the runtime-compiled
     # and precompiled engines, and without them Kokoro silently falls back to the CPU.
     "take": "*.dll"},
]


# Act mode's eyes: Qwen2.5-VL-3B (screens, UI text, and boxes around what it's asked to find) in the
# llama.cpp CUDA build's multimodal server. 2.8 GB.
HF_VL = "https://huggingface.co/ggml-org/Qwen2.5-VL-3B-Instruct-GGUF/resolve/main/"
VISION = [
    {"name": "Qwen2.5-VL-3B-Instruct-Q4_K_M.gguf", "dir": "vision", "size": 1929901056, "url": HF_VL + "Qwen2.5-VL-3B-Instruct-Q4_K_M.gguf",
     "sha256": "d02fe9b69ad8cadbbd228e387667af66612c44bed29ffc8eb1e7caf9ac486c12"},
    {"name": "mmproj-Qwen2.5-VL-3B-Instruct-Q8_0.gguf", "dir": "vision", "size": 844757728, "url": HF_VL + "mmproj-Qwen2.5-VL-3B-Instruct-Q8_0.gguf",
     "sha256": "980c9b2f78c04e6cff93d277ada09e768394f112d75db3b4e9dea8a69f9fb904"},
]


def setup_vision(root: Path) -> None:
    prog = Progress(LOCAL / "setup.json", sum(i["size"] for i in VISION))
    try:
        for item in VISION:
            download(item, root / item["dir"], prog)
        (root / "vision" / ".ready").write_text(json.dumps({"model": VISION[0]["name"], "at": time.time()}))
        prog.update("Ready", final=True)
    except Exception as e:
        prog.update("Setup stopped", error=str(e))
        raise


def unpack_wheel(path: Path, dest: Path, item: dict) -> None:
    """Takes only the listed parts out of a wheel (a zip), then deletes it."""
    with zipfile.ZipFile(path) as z:
        for m in z.infolist():
            name = m.filename
            if any(x in name for x in item.get("skip", [])):
                continue
            if "flat_to" in item:
                base = name.rsplit("/", 1)[-1]
                # "*.dll": all of them. cuDNN loads its engines on demand, and which ones depends on the GPU.
                if base in item["take"] or (item["take"] == "*.dll" and base.lower().endswith(".dll")):
                    out = dest / item["flat_to"] / base
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(z.read(m))
            elif any(name.startswith(t) for t in item["take"]) and not name.endswith("/"):
                out = (dest / name).resolve()
                if str(out).startswith(str(dest.resolve())):
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(z.read(m))
    path.unlink()


def setup_voice_gpu(root: Path) -> None:
    if nvidia_cuda() != "13.5" or not (root / "llama.cpp-cuda" / "cudart64_13.dll").exists():
        emit(ev="setup", step="The GPU voice needs an NVIDIA GPU with driver 580 or newer", error="unsupported", finished=True)
        return
    dest = root / "voice-gpu"
    prog = Progress(LOCAL / "setup.json", sum(i["size"] for i in VOICE_GPU))
    try:
        for item in VOICE_GPU:
            path = download(item, dest, prog)
            prog.update(f"Unpacking {item['name']}")
            unpack_wheel(path, dest, item)
        (dest / ".ready").write_text(json.dumps({"onnxruntime": "1.32.0", "cudnn": "9.29.0.40", "at": time.time()}))
        prog.update("Ready", final=True)
    except Exception as e:
        prog.update("Setup stopped", error=str(e))
        raise


def emit(**kw) -> None:
    print(json.dumps(kw), flush=True)


def nvidia_cuda() -> str | None:
    """The CUDA build this PC's NVIDIA driver can run, or None without a usable NVIDIA GPU."""
    exe = shutil.which("nvidia-smi") or r"C:\Windows\System32\nvidia-smi.exe"
    try:
        out = subprocess.run([exe, "--query-gpu=driver_version,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10, creationflags=0x08000000).stdout.strip()
        driver, mem = [x.strip() for x in out.splitlines()[0].split(",")]
    except Exception:
        return None
    if float(mem) < 2000:  # under 2 GB of video memory isn't worth it
        return None
    return "13.5" if float(driver.split(".")[0]) >= 580 else "12.4"


class Progress:
    def __init__(self, path: Path, total: int):
        self.path, self.total, self.done, self.step, self.t = path, total, 0, "", 0.0

    def update(self, step: str, add: int = 0, final: bool = False, error: str = "") -> None:
        self.done += add
        self.step = step
        now = time.time()
        if final or error or now - self.t > 0.5:
            self.t = now
            state = {"step": step, "done_mb": round(self.done / 1e6), "total_mb": round(self.total / 1e6),
                     "percent": round(100 * self.done / max(1, self.total)), "finished": final, "error": error}
            emit(ev="setup", **state)
            try:
                self.path.write_text(json.dumps(state))
            except OSError:
                pass


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(item: dict, dest: Path, prog: Progress) -> Path:
    """Resumable download into dest/<name>, verified against the pinned SHA-256."""
    dest.mkdir(parents=True, exist_ok=True)
    final = dest / item["name"]
    if final.exists() and final.stat().st_size == item["size"]:
        prog.update(f"Checking {item['name']}", item["size"])
        return final
    part = final.with_suffix(final.suffix + ".part")
    have = part.stat().st_size if part.exists() else 0
    prog.update(f"Downloading {item['name']}", have)
    url = item.get("url") or GH + item["name"]
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AetherSetup/0.1", **({"Range": f"bytes={have}-"} if have else {})})
            with urllib.request.urlopen(req, timeout=30) as r, open(part, "ab" if have else "wb") as f:
                if have and r.status != 206:  # server ignored the range: start over
                    f.truncate(0)
                    prog.update(f"Downloading {item['name']}", -have)
                    have = 0
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    have += len(chunk)
                    prog.update(f"Downloading {item['name']}", len(chunk))
            break
        except Exception as e:
            if attempt == 4:
                raise
            prog.update(f"Retrying {item['name']} ({e})")
            time.sleep(2 * (attempt + 1))
            have = part.stat().st_size if part.exists() else 0
    prog.update(f"Verifying {item['name']}")
    if sha256(part) != item["sha256"]:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{item['name']} failed its checksum; it was deleted. Run setup again.")
    os.replace(part, final)
    return final


def unzip(archive: Path, dest: Path) -> None:
    with zipfile.ZipFile(archive) as z:
        for m in z.infolist():
            target = (dest / m.filename).resolve()
            if not str(target).startswith(str(dest.resolve())):  # no paths outside the folder
                continue
            z.extract(m, dest)
    archive.unlink()


def setup(root: Path, with_gpu: bool = True) -> None:
    cuda = nvidia_cuda() if with_gpu else None
    items = [LFM] + ([] if (root / "llama.cpp" / "llama-server.exe").exists() else LLAMA_CPU)
    if cuda and not (root / "llama.cpp-cuda" / "llama-server.exe").exists():
        items += LLAMA_CUDA[cuda]
    total = sum(i["size"] for i in items) + 35_000_000
    prog = Progress(LOCAL / "setup.json", total)
    LOCAL.mkdir(parents=True, exist_ok=True)
    try:
        for item in items:
            path = download(item, root / item["dir"], prog)
            if path.suffix == ".zip":
                prog.update(f"Unpacking {item['name']}")
                unzip(path, root / item["dir"])
        prog.update("Getting Needle 3 and Whistle")
        os.environ.setdefault("CACTUS_TELEMETRY", "0")
        os.environ.pop("HF_HUB_OFFLINE", None)
        import cactus
        cactus.Cactus(tools="[]", stateless=True).close()
        from cactus.agent import whistle  # speech to text for voice mode (16 MB)
        whistle.Whistle()
        prog.update("Ready", 35_000_000, final=True)
        (root / ".ready").write_text(json.dumps({"llama": LLAMA_TAG, "cuda": cuda, "at": time.time()}))
    except Exception as e:
        prog.update("Setup stopped", error=str(e))
        raise


def models_dir() -> Path:
    """Where the models live: AETHER_MODELS, a development checkout's models/, else %LOCALAPPDATA%."""
    here = Path(__file__).resolve().parent
    if os.environ.get("AETHER_MODELS"):
        return Path(os.environ["AETHER_MODELS"])
    for p in [here, *here.parents][:4]:
        if (p / "models" / "lfm").is_dir():
            return p / "models"
    return LOCAL / "models"


def is_ready(root: Path | None = None) -> bool:
    root = root or models_dir()
    return (root / ".ready").exists() and any((root / "lfm").glob("*.gguf")) and (root / "llama.cpp" / "llama-server.exe").exists()


if __name__ == "__main__":
    target = Path(sys.argv[sys.argv.index("--dir") + 1]) if "--dir" in sys.argv else models_dir()
    if "--voice-gpu" in sys.argv:
        setup_voice_gpu(target)
    elif "--vision" in sys.argv:
        setup_vision(target)
    else:
        setup(target, with_gpu="--no-gpu" not in sys.argv)
