"""Text-to-speech benchmark: pauses, speed, first audio.

    python bench/tts_bench.py [--voice af_heart] [--device cpu|cuda]

Pauses are measured as stretches quieter than -40 dB (relative to the loudest 1% of the audio)
longer than 60 ms, inside each synthesised chunk (the model's own pauses) and at the joins between
chunks (the model's leading + trailing silence, which Aether adds when it speaks chunk by chunk).
Natural speech: roughly 150-350 ms after a comma, 350-700 ms between sentences.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TEXTS = [
    "Yes, I understand.",
    "Your battery is at twenty percent, and it isn't charging. You have about twelve minutes left.",
    "I found three PDFs in Downloads. The newest is the invoice from Tuesday.",
    "That's a good idea. However, there's one problem we need to fix first.",
]


def gaps(a: np.ndarray, sr: int, floor_db: float = -40.0, min_ms: float = 60.0) -> tuple[float, float, list[float]]:
    """Leading silence, trailing silence and inner pauses (seconds)."""
    win = int(sr * 0.01)
    frames = len(a) // win
    if frames == 0:
        return 0.0, 0.0, []
    rms = np.sqrt(np.mean(a[: frames * win].reshape(frames, win) ** 2, axis=1) + 1e-12)
    ref = np.percentile(rms, 99)
    quiet = 20 * np.log10(rms / ref) < floor_db
    loud = np.where(~quiet)[0]
    if len(loud) == 0:
        return len(a) / sr, 0.0, []
    lead, trail = loud[0] * 0.01, (frames - 1 - loud[-1]) * 0.01
    inner, run = [], 0
    for q in quiet[loud[0]:loud[-1] + 1]:
        if q:
            run += 1
        else:
            if run * 10 >= min_ms:
                inner.append(run * 0.01)
            run = 0
    return lead, trail, inner


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--voice", default="af_heart")
    ap.add_argument("--device", default="cpu")
    args = ap.parse_args()
    from openvox.tts import TTSEngine
    from aether_voice import chunks_for_speech
    tts = TTSEngine(device=args.device)
    list(tts.stream("Warm up.", voice=args.voice))
    joins, inner_all, rtfs, firsts = [], [], [], []
    for text in TEXTS:
        chunks = chunks_for_speech(text)
        prev_trail = None
        t0 = time.perf_counter()
        first = None
        total = 0.0
        for c in chunks:
            for r in tts.stream(c, voice=args.voice):
                if first is None:
                    first = time.perf_counter() - t0
                a = np.asarray(r.audio, np.float32)
                total += len(a) / r.sample_rate
                lead, trail, inner = gaps(a, r.sample_rate)
                inner_all += inner
                if prev_trail is not None:
                    joins.append(prev_trail + lead)
                prev_trail = trail
        rtfs.append((time.perf_counter() - t0) / total)
        firsts.append(first)
        print(f"{len(chunks)} chunks  first audio {first:.2f}s  {text}")
    print(f"\nvoice {args.voice} on {args.device}")
    print(f"  pauses inside chunks (model):  n={len(inner_all)}  median {np.median(inner_all) * 1000 if inner_all else 0:.0f} ms  max {max(inner_all, default=0) * 1000:.0f} ms")
    print(f"  silence at chunk joins:        n={len(joins)}  median {np.median(joins) * 1000 if joins else 0:.0f} ms  max {max(joins, default=0) * 1000:.0f} ms")
    print(f"  first audio: median {np.median(firsts):.2f} s   real-time factor: {np.median(rtfs):.2f} (lower is faster)")


if __name__ == "__main__":
    main()
