"""Speech-to-text benchmark: word error rate, proper nouns, speed.

    python bench/stt_bench.py                     synthetic set (OpenVox voices, clean / noisy / fast)
    python bench/stt_bench.py --dir RECORDINGS    your recordings: name.wav + name.txt (what was said);
                                                  names ending "-noise" were read with background noise
    options: --engine whistle|faster-whisper[:MODEL]   --json results.json

The synthetic set is made with Aether's own voices, so it is cleaner and more regular than real
speech: treat it as a regression baseline, not a measure of how well Aether understands people.
Real recordings, with human-checked transcripts, are the real measure.

WER = (substitutions + deletions + insertions) / reference words.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
PROPER = ["Aether", "OpenVox", "Zashiron", "Needle", "Kokoro", "Whistle", "Alpha", "Lisbon", "Daniel", "Sam", "Nate", "Heart"]
RATE = 16000


def words(s: str) -> list[str]:
    s = s.lower().replace("'s", "s").replace("-", " ")
    return re.findall(r"[a-z0-9]+", s)


def edit_ops(ref: list[str], hyp: list[str]) -> tuple[int, int, int]:
    """Substitutions, deletions, insertions (Levenshtein alignment)."""
    n, m = len(ref), len(hyp)
    d = np.zeros((n + 1, m + 1), np.int32)
    d[:, 0] = np.arange(n + 1)
    d[0, :] = np.arange(m + 1)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i, j] = min(d[i - 1, j] + 1, d[i, j - 1] + 1, d[i - 1, j - 1] + (ref[i - 1] != hyp[j - 1]))
    i, j, s, de, ins = n, m, 0, 0, 0
    while i > 0 or j > 0:
        if i > 0 and j > 0 and d[i, j] == d[i - 1, j - 1] + (ref[i - 1] != hyp[j - 1]):
            s += ref[i - 1] != hyp[j - 1]
            i, j = i - 1, j - 1
        elif i > 0 and d[i, j] == d[i - 1, j] + 1:
            de, i = de + 1, i - 1
        else:
            ins, j = ins + 1, j - 1
    return s, de, ins


def synthetic() -> list[tuple[str, str, np.ndarray]]:
    """(condition, text, audio at 16 kHz) for each sentence, voice and condition."""
    from openvox.tts import TTSEngine
    from voice_session import _resample
    tts = TTSEngine(device="cpu")
    sents = [l.strip() for l in (HERE / "sentences.txt").read_text(encoding="utf-8").splitlines() if l.strip()]
    rng = np.random.default_rng(7)
    voices = ["af_heart", "am_michael", "bf_emma", "bm_george"]
    out = []
    for i, text in enumerate(sents):
        voice = voices[i % len(voices)]
        chunks = [(c.audio, c.sample_rate) for c in tts.stream(text, voice=voice)]
        sr = chunks[0][1]
        audio = _resample(np.concatenate([np.asarray(a, np.float32) for a, _ in chunks]), sr, RATE)
        out.append((f"clean/{voice}", text, audio))
        # Noisy: pink-ish noise at 10 dB SNR (a fan, a busy room).
        white = rng.standard_normal(len(audio)).astype(np.float32)
        pink = np.convolve(white, np.ones(8) / 8, mode="same")
        p_sig, p_noise = float(np.mean(audio ** 2)), float(np.mean(pink ** 2))
        out.append((f"noisy10dB/{voice}", text, audio + pink * np.sqrt(p_sig / (p_noise * 10 ** (10 / 10)))))
        if i % 2 == 0:  # fast speech: every other sentence, 1.25x
            idx = np.arange(0, len(audio), 1.25)
            out.append((f"fast1.25/{voice}", text, np.interp(idx, np.arange(len(audio)), audio).astype(np.float32)))
    return out


def recordings(folder: Path) -> list[tuple[str, str, np.ndarray]]:
    import wave
    from voice_session import _resample
    out = []
    for wav in sorted(folder.glob("*.wav")):
        txt = wav.with_suffix(".txt")
        if not txt.exists():
            continue
        with wave.open(str(wav)) as w:
            sr, ch = w.getframerate(), w.getnchannels()
            a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
        if ch > 1:
            a = a.reshape(-1, ch).mean(1)
        out.append(("noisy" if wav.stem.endswith("-noise") else "quiet", txt.read_text(encoding="utf-8").strip(), _resample(a, sr, RATE)))
    return out


def engine(name: str):
    if name == "whistle":
        import voice_io
        import vocab
        voice_io.fix_name = lambda t: t  # measure Whistle itself; the vocabulary is the "fixed" column
        ears = voice_io.Ears()
        ears.warm()
        return lambda a: ears.transcribe(a)["text"], vocab.fix
    if name.startswith("faster-whisper"):
        from faster_whisper import WhisperModel
        model = WhisperModel(name.split(":", 1)[1] if ":" in name else "distil-large-v3", device="auto", compute_type="int8")
        import vocab
        return lambda a: " ".join(s.text for s in model.transcribe(a, language="en", beam_size=5)[0]).strip(), vocab.fix
    raise SystemExit(f"unknown engine {name}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir")
    ap.add_argument("--engine", default="whistle")
    ap.add_argument("--json")
    args = ap.parse_args()
    data = recordings(Path(args.dir)) if args.dir else synthetic()
    transcribe, fix = engine(args.engine)
    transcribe(np.zeros(RATE, np.float32))  # warm up
    by: dict[str, dict] = {}
    worst = []
    for cond, ref, audio in data:
        t = time.perf_counter()
        hyp = transcribe(audio)
        ms = (time.perf_counter() - t) * 1000
        for variant, h in (("raw", hyp), ("fixed", fix(hyp) if fix else hyp)):
            key = (cond.split("/")[0], variant)
            b = by.setdefault(key, {"S": 0, "D": 0, "I": 0, "N": 0, "pn_ok": 0, "pn_n": 0, "ms": 0.0, "sec": 0.0, "n": 0})
            s, d, i = edit_ops(words(ref), words(h))
            b["S"] += s; b["D"] += d; b["I"] += i; b["N"] += len(words(ref))
            for p in PROPER:
                if re.search(rf"\b{p}\b", ref):
                    b["pn_n"] += 1
                    b["pn_ok"] += bool(re.search(rf"\b{p}\b", h, re.I))
            b["ms"] += ms; b["sec"] += len(audio) / RATE; b["n"] += 1
            if variant == "fixed" and s + d + i:
                worst.append((s + d + i, cond, ref, h))
    print(f"\nengine: {args.engine}   items: {len(data)}   ({'your recordings' if args.dir else 'synthetic, OpenVox voices'})\n")
    print(f"{'condition':12} {'variant':7} {'WER%':>6} {'sub':>4} {'del':>4} {'ins':>4} {'names%':>7} {'ms/item':>8} {'x realtime':>10}")
    results = {}
    for (cond, variant), b in sorted(by.items()):
        wer = 100 * (b["S"] + b["D"] + b["I"]) / max(1, b["N"])
        pn = 100 * b["pn_ok"] / max(1, b["pn_n"])
        print(f"{cond:12} {variant:7} {wer:6.1f} {b['S']:4} {b['D']:4} {b['I']:4} {pn:7.1f} {b['ms'] / b['n']:8.0f} {b['sec'] * 1000 / max(1, b['ms']):10.0f}")
        results[f"{cond}/{variant}"] = {"wer": round(wer, 2), "names": round(pn, 1), "ms_per_item": round(b["ms"] / b["n"])}
    print("\nworst (after the name fix):")
    for e, cond, ref, h in sorted(worst, reverse=True)[:10]:
        print(f"  {e} {cond:20} REF {ref}\n  {'':23} HYP {h}")
    if args.json:
        Path(args.json).write_text(json.dumps({"engine": args.engine, "results": results}, indent=2))


if __name__ == "__main__":
    main()
