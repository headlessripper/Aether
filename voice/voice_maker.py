"""Make a voice for Aether from recordings of a person (Stage 4: voice creation).

Kokoro (the reading voice) can't clone, and Chatterbox (OpenVox's cloner) is 5-9x slower than real
time on a 4 GB laptop GPU, too slow to read with. So instead this finds the Kokoro voice that sounds
most like the samples: Kokoro's voices are style arrays that can be blended, and the speaker encoder
(speaker.py) scores how close each candidate sounds to the person. The result is an ordinary Kokoro
voice ("custom:<id>"), as fast as the built-in ones.

    report = analyze(clips)                         # per-clip quality, before anything is made
    voice = fit(clips, name="Narrator", on_progress=print)

Search: every built-in voice is scored, the best five are blended (weights searched), then the blend
is refined by small steps that stay inside the range real Kokoro voices span. Candidates are scored
on two sentences; the result is judged on two different ones, so the search can't just learn to fool
the encoder on its own test.
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

import speaker

SR = 16000
FIT_TEXT = ["The quick morning light settled over the quiet harbour, and could you tell me when the boats leave?"]
HOLDOUT_TEXT = ["I found three new messages, and one of them looks important.",
                "Let's take a short break, then finish the rest of the chapter together."]
LANGS = {"a": "en-us", "b": "en-gb"}


# ---------------------------------------------------------------- audio
def to_16k(audio: np.ndarray, sr: int) -> np.ndarray:
    audio = np.asarray(audio, np.float32)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sr == SR:
        return audio
    n = int(round(len(audio) * SR / sr))
    if sr > SR:  # simple low-pass first: average over the decimation ratio
        k = max(1, int(round(sr / SR)))
        if k > 1:
            audio = np.convolve(audio, np.ones(k, np.float32) / k, mode="same")
    return np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)


def load_audio(path: str | Path) -> np.ndarray:
    """Any audio or video file as 16 kHz mono (WAV directly; everything else through PyAV)."""
    path = Path(path)
    if path.suffix.lower() == ".wav":
        import wave
        try:
            with wave.open(str(path)) as w:
                if w.getsampwidth() == 2:
                    a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
                    if w.getnchannels() > 1:
                        a = a.reshape(-1, w.getnchannels())
                    return to_16k(a, w.getframerate())
        except wave.Error:
            pass
    import av
    out = []
    with av.open(str(path)) as f:
        stream = f.streams.audio[0]
        res = av.AudioResampler(format="flt", layout="mono", rate=SR)
        for frame in f.decode(stream):
            for r in res.resample(frame):
                out.append(r.to_ndarray().reshape(-1))
        for r in res.resample(None):
            out.append(r.to_ndarray().reshape(-1))
    return np.concatenate(out).astype(np.float32) if out else np.zeros(0, np.float32)


# ---------------------------------------------------------------- quality
@dataclass
class ClipReport:
    seconds: float
    speech_seconds: float
    level_db: float
    snr_db: float
    clipped: float
    similarity: float | None = None     # to the other clips: is it the same person?
    problems: list[str] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return not any(p.startswith("!") for p in self.problems)


def _frames_db(a: np.ndarray, n: int = 480) -> np.ndarray:
    m = len(a) // n
    if m == 0:
        return np.array([-100.0])
    f = a[: m * n].reshape(m, n)
    return 10 * np.log10(np.maximum(1e-10, np.mean(f * f, axis=1)))


def analyze_clip(a: np.ndarray) -> ClipReport:
    db = _frames_db(a)
    noise = float(np.percentile(db, 10))
    voice = float(np.percentile(db, 90))
    speech = db > max(noise + 10, voice - 25)
    rep = ClipReport(seconds=len(a) / SR, speech_seconds=float(speech.sum()) * 0.03,
                     level_db=round(voice, 1), snr_db=round(voice - noise, 1),
                     clipped=float(np.mean(np.abs(a) > 0.99)))
    if rep.speech_seconds < 2.0:
        rep.problems.append("!Too little speech (needs at least 2 seconds)")
    if rep.clipped > 0.002:
        rep.problems.append("!Distorted: the recording is too loud and clips")
    if rep.snr_db < 15:
        rep.problems.append("!Too noisy: the voice is barely above the background")
    elif rep.snr_db < 25:
        rep.problems.append("Some background noise")
    if rep.level_db < -40:
        rep.problems.append("Quiet recording")
    return rep


def analyze(clips: list[np.ndarray], enc: speaker.SpeakerEncoder | None = None) -> dict:
    """Per-clip quality, plus whether all clips are the same person. Clips marked unusable are left out."""
    enc = enc or speaker.SpeakerEncoder()
    reps = [analyze_clip(c) for c in clips]
    embs = [enc.embed(c) if r.usable else None for c, r in zip(clips, reps)]
    good = [e for e in embs if e is not None]
    if len(good) >= 2:
        centre = np.mean(good, axis=0)
        centre /= np.linalg.norm(centre)
        for r, e in zip(reps, embs):
            if e is not None:
                r.similarity = round(float(e @ centre), 3)
                if r.similarity < 0.65:
                    r.problems.append("!Sounds like a different person or a very different microphone")
    usable = [i for i, r in enumerate(reps) if r.usable]
    total = sum(reps[i].speech_seconds for i in usable)
    summary = []
    if total < 20:
        summary.append(f"{total:.0f} s of usable speech; 30 s or more gives a closer voice.")
    return {"clips": [dict(r.__dict__, usable=r.usable) for r in reps], "usable": usable,
            "speech_seconds": round(total, 1), "summary": summary}


# ---------------------------------------------------------------- fitting
class _Kokoro:
    def __init__(self, device: str | None = None):
        import voice_io
        device = device or os.environ.get("AETHER_VOICE_FIT_DEVICE") or ("cuda" if voice_io.gpu_runtime() else "cpu")
        from openvox.tts.kokoro_backend import KokoroBackend
        self.k = KokoroBackend(device=device)._kokoro
        self.bank = {n: np.asarray(self.k.get_voice_style(n), np.float32) for n in self.k.get_voices()
                     if n[0] in LANGS and n[1] in "fm" and n != "am_santa"}

    def say(self, texts: list[str], style: np.ndarray, lang: str) -> np.ndarray:
        parts = []
        for t in texts:
            a, sr = self.k.create(t, voice=style, speed=1.0, lang=lang)
            parts.append(to_16k(a, sr))
            parts.append(np.zeros(SR // 5, np.float32))
        return np.concatenate(parts)


@dataclass
class FitResult:
    style: np.ndarray
    lang: str
    similarity: float          # held-out sentences vs the person
    nearest_builtin: str
    nearest_similarity: float  # the best single built-in voice, same held-out sentences
    ceiling: float             # how similar the person's own clips are to each other
    evals: int
    seconds: float


def fit(clips: list[np.ndarray], *, on_progress=None, budget_s: float = 420.0, seed: int = 0,
        accent: str | None = None, enc: speaker.SpeakerEncoder | None = None) -> FitResult:
    """Find the Kokoro voice closest to the speaker in `clips` (16 kHz). accent: "a"/"b" or None (best)."""
    t0 = time.time()
    enc = enc or speaker.SpeakerEncoder()
    rng = np.random.default_rng(seed)
    progress = on_progress or (lambda *_: None)
    embs = [e for e in (enc.embed(c) for c in clips) if e is not None]
    if not embs:
        raise ValueError("no usable speech in the samples")
    target = np.mean(embs, axis=0)
    target /= np.linalg.norm(target)
    ceiling = float(np.mean([e @ target for e in embs])) if len(embs) > 1 else 1.0

    kok = _Kokoro()
    evals = [0]

    def emb_of(style, lang, texts=FIT_TEXT):
        evals[0] += 1
        return enc.embed(kok.say(texts, style, lang))

    def score(style, lang, texts=FIT_TEXT):
        e = emb_of(style, lang, texts)
        return -1.0 if e is None else float(e @ target)

    # 1. every built-in voice (their embeddings are computed once per PC and cached)
    names = [n for n in kok.bank if accent is None or n[0] == accent]
    cache = _bank_cache()
    for i, n in enumerate(names):
        if n not in cache:
            cache[n] = emb_of(kok.bank[n], LANGS[n[0]]).tolist()
            _bank_cache(cache)
        progress("Comparing with Aether's voices", (i + 1) / len(names) * 0.3)
    base = {n: float(np.asarray(cache[n]) @ target) for n in names}
    t1 = time.time()  # the search budget starts here (caching the built-in voices is a one-off)
    ranked = sorted(base, key=base.get, reverse=True)
    lang_key = ranked[0][0]
    lang = LANGS[lang_key]
    group = [n for n in ranked if n[0] == lang_key]
    top = group[:5]
    V = np.stack([kok.bank[n] for n in top])            # (5, 510, 1, 256)

    # 2. blend weights (softmax), coordinate search
    def blend(w):
        p = np.exp(w - w.max())
        p /= p.sum()
        return np.tensordot(p, V, axes=1).astype(np.float32)

    w = np.zeros(len(top))
    w[0] = 1.0
    best_style, best = blend(w), score(blend(w), lang)
    step, deadline_b = 1.0, t1 + budget_s * 0.45
    while step > 0.12 and time.time() < deadline_b:
        improved = False
        for i in rng.permutation(len(top)):
            for sgn in (1, -1):
                cand = w.copy()
                cand[i] += sgn * step
                s = score(blend(cand), lang)
                if s > best:
                    w, best, best_style, improved = cand, s, blend(cand), True
                    break
            progress("Blending the closest voices", min(0.6, 0.3 + (time.time() - t1) / budget_s * 0.67))
            if time.time() > deadline_b:
                break
        if not improved:
            step /= 2

    # 3. small steps, kept inside the span of real voices (so it still sounds like speech)
    G = np.stack([kok.bank[n] for n in group])
    lo, hi, spread = G.min(0), G.max(0), G.std(0)
    sigma, fails = 0.25, 0
    while time.time() < t1 + budget_s and sigma > 0.03:
        cand = np.clip(best_style + rng.standard_normal(best_style.shape).astype(np.float32) * spread * sigma, lo, hi)
        s = score(cand, lang)
        if s > best:
            best, best_style, fails = s, cand, 0
        else:
            fails += 1
            if fails >= 8:
                sigma *= 0.6
                fails = 0
        progress("Refining", min(0.97, 0.3 + (time.time() - t1) / budget_s * 0.67))

    held = score(best_style, lang, HOLDOUT_TEXT)
    near = score(kok.bank[ranked[0]], LANGS[ranked[0][0]], HOLDOUT_TEXT)
    if near >= held:   # the search didn't generalise: the best built-in voice is as close
        best_style, held = kok.bank[ranked[0]].copy(), near
    progress("Done", 1.0)
    return FitResult(best_style, lang, round(held, 3), ranked[0], round(near, 3), round(ceiling, 3),
                     evals[0], round(time.time() - t0, 1))


def _bank_cache(update: dict | None = None) -> dict:
    """Speaker embeddings of the built-in voices on FIT_TEXT, cached beside the custom voices."""
    from openvox.tts import custom_voices
    p = custom_voices.folder() / ".builtin-embeddings.json"
    key = f"{speaker.N_MELS}|{FIT_TEXT[0]}"
    if update is not None:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"key": key, "voices": update}), encoding="utf-8")
        return update
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d["voices"] if d.get("key") == key else {}
    except Exception:
        return {}


# ---------------------------------------------------------------- saving
def slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:40]
    return s or "voice"


def save(name: str, result: FitResult, *, description: str = "", consent: str = "", folder: Path | None = None) -> str:
    from openvox.tts import custom_voices
    folder = folder or custom_voices.folder()
    folder.mkdir(parents=True, exist_ok=True)
    vid, n = slug(name), 2
    base_id = vid
    while (folder / f"{vid}.npy").exists():
        vid, n = f"{base_id}-{n}", n + 1
    np.save(folder / f"{vid}.npy", result.style.astype(np.float32))
    (folder / f"{vid}.json").write_text(json.dumps({
        "name": name, "description": description, "lang": result.lang, "made": time.time(),
        "similarity": result.similarity, "nearest_builtin": result.nearest_builtin,
        "nearest_similarity": result.nearest_similarity, "ceiling": result.ceiling,
        "consent": consent, "method": "kokoro-blend-fit v1"}, indent=1), encoding="utf-8")
    return custom_voices.PREFIX + vid


def delete(voice: str) -> None:
    from openvox.tts import custom_voices
    if not custom_voices.is_custom(voice):
        return
    vid = voice[len(custom_voices.PREFIX):]
    for ext in (".npy", ".json"):
        try:
            (custom_voices.folder() / (vid + ext)).unlink()
        except FileNotFoundError:
            pass
