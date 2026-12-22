"""Custom Kokoro voices (an Aether addition): a style array made by blending and fitting Kokoro's own
voices, saved as <dir>/<id>.npy with <id>.json beside it ({"name", "lang", ...}).

Named "custom:<id>" everywhere a voice name is accepted. The folder is OPENVOX_CUSTOM_VOICES, else
Aether's (%LOCALAPPDATA%/Zashiron/Aether/voices)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np

PREFIX = "custom:"
_cache: dict[str, tuple[float, np.ndarray, str]] = {}


def folder() -> Path:
    env = os.environ.get("OPENVOX_CUSTOM_VOICES")
    if env:
        return Path(env)
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Zashiron" / "Aether" / "voices"


def is_custom(name) -> bool:
    return isinstance(name, str) and name.startswith(PREFIX)


def names() -> list[str]:
    d = folder()
    return sorted(PREFIX + p.stem for p in d.glob("*.npy")) if d.is_dir() else []


def info(name: str) -> dict:
    p = folder() / (name[len(PREFIX):] + ".json")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def get(name: str) -> tuple[np.ndarray, str]:
    """(style array, language) for a custom voice; raises ValueError if there's no such voice."""
    vid = name[len(PREFIX):]
    if not vid or any(c in vid for c in "/\\:") or vid.startswith("."):
        raise ValueError(f"Unknown voice '{name}'")
    p = folder() / (vid + ".npy")
    try:
        mtime = p.stat().st_mtime
    except OSError:
        raise ValueError(f"Unknown voice '{name}'") from None
    hit = _cache.get(vid)
    if hit is None or hit[0] != mtime:
        style = np.load(p).astype(np.float32)
        lang = info(name).get("lang", "en-us")
        _cache[vid] = hit = (mtime, style, lang)
    return hit[1], hit[2]
