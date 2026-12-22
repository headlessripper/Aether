"""Whistle vs Whisper on long real speech with no transcript (a lecture, a video).

    python bench/real_bench.py AUDIO.wav [--model distil-large-v3] [--minutes 15]

Whisper transcribes the whole recording and splits it into utterances; Whistle then hears each of the
same utterances, as voice mode would. Without a human transcript this measures disagreement with
Whisper, not true accuracy: where they differ, read the pairs printed at the end to see who is right.
TERMS counts domain words each one gets (the words a dictation user cares about most).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from stt_bench import edit_ops, words  # noqa: E402

RATE = 16000
TERMS = ["arduino", "bluetooth", "hc-06", "hc 06", "module", "serial", "baud", "pin", "led", "app",
         "android", "voltage", "resistor", "ground", "transmit", "receive", "pairing", "library", "code", "upload"]


def load(path: str) -> np.ndarray:
    with wave.open(path) as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("--model", default="distil-large-v3")
    ap.add_argument("--minutes", type=float, default=0)
    ap.add_argument("--out")
    args = ap.parse_args()
    audio = load(args.audio)
    if args.minutes:
        audio = audio[: int(args.minutes * 60 * RATE)]
    from faster_whisper import WhisperModel
    try:
        model = WhisperModel(args.model, device="cuda", compute_type="int8_float16")
        device = "cuda"
        list(model.transcribe(np.zeros(RATE, np.float32), language="en")[0])
    except Exception as e:  # noqa: BLE001
        print(f"(GPU not usable for Whisper: {str(e)[:120]}; using CPU)")
        model = WhisperModel(args.model, device="cpu", compute_type="int8")
        device = "cpu"
    t = time.perf_counter()
    segs = [s for s in model.transcribe(audio, language="en", beam_size=5, vad_filter=True,
                                        condition_on_previous_text=False)[0]]
    whisper_s = time.perf_counter() - t
    print(f"Whisper {args.model} on {device}: {len(segs)} utterances, {len(audio) / RATE / 60:.1f} min in {whisper_s:.0f} s")

    import voice_io
    import vocab
    voice_io.fix_name = lambda x: x
    ears = voice_io.Ears()
    ears.warm()
    rows, wh_s = [], 0.0
    S = D = I = N = 0
    term_w = term_s = 0
    for seg in segs:
        a = audio[int(seg.start * RATE): int(seg.end * RATE) + int(0.2 * RATE)]
        if len(a) < RATE * 0.4:
            continue
        t = time.perf_counter()
        heard = vocab.fix(ears.transcribe(a)["text"])
        wh_s += time.perf_counter() - t
        ref = seg.text.strip()
        s, d, i = edit_ops(words(ref), words(heard))
        S += s; D += d; I += i; N += len(words(ref))
        lw, lh = ref.lower(), heard.lower()
        for term in TERMS:
            k = len(re.findall(rf"\b{re.escape(term)}\b", lw))
            term_w += k
            term_s += min(k, len(re.findall(rf"\b{re.escape(term)}\b", lh)))
        rows.append({"start": round(seg.start, 1), "whisper": ref, "whistle": heard, "diff": s + d + i})
    dis = 100 * (S + D + I) / max(1, N)
    print(f"Whistle: {len(rows)} utterances in {wh_s:.0f} s ({wh_s * 1000 / max(1, len(rows)):.0f} ms each)")
    print(f"Disagreement with Whisper: {dis:.1f}% of words  (sub {S}, del {D}, ins {I}, of {N})")
    print(f"Domain terms Whisper heard: {term_w}; Whistle heard the same {term_s} ({100 * term_s / max(1, term_w):.0f}%)")
    print("\nBiggest differences:")
    for r in sorted(rows, key=lambda r: -r["diff"])[:12]:
        print(f"  [{r['start']:>6}s] WHISPER {r['whisper']}\n  {'':9} WHISTLE {r['whistle']}")
    if args.out:
        Path(args.out).write_text(json.dumps({"model": args.model, "device": device, "disagreement": round(dis, 2),
                                              "terms_whisper": term_w, "terms_whistle_same": term_s,
                                              "whisper_seconds": round(whisper_s), "whistle_seconds": round(wh_s),
                                              "rows": rows}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
