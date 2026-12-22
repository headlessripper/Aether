"""Who is speaking: voice enrollment and verification, without PyTorch.

A numpy port of the speaker encoder that ships with Chatterbox (ve.safetensors, MIT, 5.7 MB; the
Resemblyzer design: 40-band mel spectrogram -> 3-layer LSTM -> 256-d unit vector). OpenVox runs it
through PyTorch for diarization; Aether can't ship gigabytes of PyTorch for a 1.4M-parameter
network, so the forward pass is done here, checked against the original (test_speaker.py).

    enc = SpeakerEncoder()
    you = enc.embed(clip)                  # 256-d unit vector
    VoiceID.enroll([clip1, clip2, ...])    # saves your voiceprint (Aether's data folder)
    VoiceID.load().check(utterance)        # -> similarity 0..1 and is_you

Voiceprints stay on this PC; forgetting deletes the file.
"""
from __future__ import annotations

import json
import os
import struct
import time
from pathlib import Path

import numpy as np

SR = 16000
N_FFT, HOP, N_MELS, PARTIAL = 400, 160, 40, 160
STORE = Path(os.environ.get("LOCALAPPDATA", ".")) / "Zashiron" / "Aether" / "voiceprint.json"


def weights_path() -> Path | None:
    """ve.safetensors: Aether's models folder, else the Hugging Face cache (Chatterbox)."""
    here = Path(__file__).resolve().parents[1] / "models" / "speaker" / "ve.safetensors"
    if here.exists():
        return here
    hub = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub" / "models--ResembleAI--chatterbox" / "snapshots"
    for snap in sorted(hub.glob("*"), reverse=True) if hub.exists() else []:
        if (snap / "ve.safetensors").exists():
            return snap / "ve.safetensors"
    return None


def _load_safetensors(path: Path) -> dict[str, np.ndarray]:
    raw = path.read_bytes()
    n = struct.unpack("<Q", raw[:8])[0]
    header = json.loads(raw[8:8 + n])
    base = 8 + n
    kinds = {"F32": np.float32, "F16": np.float16, "BF16": None}
    out = {}
    for name, meta in header.items():
        if name == "__metadata__":
            continue
        a, b = meta["data_offsets"]
        dt = kinds[meta["dtype"]]
        out[name] = np.frombuffer(raw[base + a: base + b], dtype=dt).reshape(meta["shape"]).astype(np.float32)
    return out


def _mel_basis() -> np.ndarray:
    """librosa.filters.mel(sr=16000, n_fft=400, n_mels=40, fmin=0, fmax=8000): Slaney scale and norm."""
    def hz_to_mel(f):
        f = np.asarray(f, float)
        lin = f / (200.0 / 3)
        log = 15.0 + np.log(np.maximum(f, 1e-10) / 1000.0) / (np.log(6.4) / 27.0)
        return np.where(f >= 1000.0, log, lin)

    def mel_to_hz(m):
        m = np.asarray(m, float)
        lin = m * (200.0 / 3)
        log = 1000.0 * np.exp((np.log(6.4) / 27.0) * (m - 15.0))
        return np.where(m >= 15.0, log, lin)

    fft_f = np.linspace(0, SR / 2, 1 + N_FFT // 2)
    mel_f = mel_to_hz(np.linspace(hz_to_mel(0), hz_to_mel(SR / 2), N_MELS + 2))
    fdiff = np.diff(mel_f)
    ramps = mel_f[:, None] - fft_f[None, :]
    lower = -ramps[:-2] / fdiff[:-1, None]
    upper = ramps[2:] / fdiff[1:, None]
    w = np.maximum(0, np.minimum(lower, upper))
    w *= (2.0 / (mel_f[2:N_MELS + 2] - mel_f[:N_MELS]))[:, None]
    return w.astype(np.float32)


_MEL = None
_WINDOW = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(N_FFT) / N_FFT)).astype(np.float32)  # periodic Hann


def mel_spectrogram(wav: np.ndarray) -> np.ndarray:
    """(T, 40) power mel spectrogram, centred frames with reflect padding (as librosa.stft)."""
    global _MEL
    if _MEL is None:
        _MEL = _mel_basis()
    y = np.pad(wav.astype(np.float32), N_FFT // 2, mode="reflect")
    n = 1 + (len(y) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n)[:, None]
    spec = np.abs(np.fft.rfft(y[idx] * _WINDOW, n=N_FFT)) ** 2
    return spec.astype(np.float32) @ _MEL.T


def trim(wav: np.ndarray, top_db: float = 20.0) -> np.ndarray:
    """Cut leading and trailing silence (as librosa.effects.trim: 2048/512 frames, top_db below the peak)."""
    if len(wav) < 2048:
        return wav
    y = np.pad(wav, 1024, mode="constant")
    n = 1 + (len(y) - 2048) // 512
    idx = np.arange(2048)[None, :] + 512 * np.arange(n)[:, None]
    db = 10 * np.log10(np.maximum(1e-10, np.mean(y[idx] ** 2, axis=1)))
    loud = np.nonzero(db > db.max() - top_db)[0]
    if len(loud) == 0:
        return wav[:0]
    return wav[loud[0] * 512: min(len(wav), (loud[-1] + 1) * 512)]


def _sigmoid(x):
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30, 30)))


class SpeakerEncoder:
    def __init__(self, path: Path | None = None):
        path = path or weights_path()
        if path is None:
            raise FileNotFoundError("the speaker encoder (ve.safetensors) isn't installed")
        w = _load_safetensors(Path(path))
        self.layers = [(w[f"lstm.weight_ih_l{k}"].T.copy(), w[f"lstm.weight_hh_l{k}"].T.copy(),
                        w[f"lstm.bias_ih_l{k}"] + w[f"lstm.bias_hh_l{k}"]) for k in range(3)]
        self.proj_w, self.proj_b = w["proj.weight"].T.copy(), w["proj.bias"]

    def _forward(self, mels: np.ndarray) -> np.ndarray:
        """(B, 160, 40) -> (B, 256) unit vectors: the LSTM's last hidden state, projected."""
        x = mels
        B, T, _ = x.shape
        for wi, wh, b in self.layers:
            H = wh.shape[0]
            h = np.zeros((B, H), np.float32)
            c = np.zeros((B, H), np.float32)
            xs = x @ wi + b                         # all time steps' input contribution at once
            out = np.empty((B, T, H), np.float32)
            for t in range(T):
                g = xs[:, t] + h @ wh
                i, f, gg, o = _sigmoid(g[:, :H]), _sigmoid(g[:, H:2 * H]), np.tanh(g[:, 2 * H:3 * H]), _sigmoid(g[:, 3 * H:])
                c = f * c + i * gg
                h = o * np.tanh(c)
                out[:, t] = h
            x = out
        e = np.maximum(0.0, h @ self.proj_w + self.proj_b)
        return e / np.maximum(1e-9, np.linalg.norm(e, axis=1, keepdims=True))

    def embed(self, wav: np.ndarray, rate: float = 1.3, min_coverage: float = 0.8) -> np.ndarray | None:
        """A 256-d unit vector for 16 kHz mono speech, or None if there's too little of it."""
        wav = trim(np.asarray(wav, np.float32))
        if len(wav) < SR * 0.5:
            return None
        mel = mel_spectrogram(wav)
        step = int(np.round((SR / rate) / PARTIAL))
        n, rem = divmod(max(len(mel) - PARTIAL + step, 0), step)
        if n == 0 or (rem + (PARTIAL - step)) / PARTIAL >= min_coverage:
            n += 1
        need = PARTIAL + step * (n - 1)
        if need > len(mel):
            mel = np.concatenate([mel, np.zeros((need - len(mel), N_MELS), np.float32)])
        parts = np.stack([mel[i * step: i * step + PARTIAL] for i in range(n)])
        e = self._forward(parts).mean(axis=0)
        return e / np.linalg.norm(e)


class VoiceID:
    """Your voiceprint, and a check of each utterance against it."""

    # Same-speaker similarity with this encoder is typically 0.75-0.9 on a phone-quality mic, other
    # speakers 0.4-0.7. The threshold is set per person at enrollment from their own clips.
    DEFAULT_THRESHOLD = 0.72

    def __init__(self, print_: np.ndarray, threshold: float, enc: SpeakerEncoder | None = None):
        self.print = print_
        self.threshold = threshold
        self.enc = enc or SpeakerEncoder()

    @classmethod
    def enroll(cls, clips: list[np.ndarray], enc: SpeakerEncoder | None = None, save: bool = True) -> "VoiceID":
        enc = enc or SpeakerEncoder()
        embs = [e for e in (enc.embed(c) for c in clips) if e is not None]
        if len(embs) < 3:
            raise ValueError("need at least 3 clips with enough speech")
        E = np.stack(embs)
        centre = E.mean(0)
        centre /= np.linalg.norm(centre)
        sims = E @ centre
        keep = E[sims >= np.median(sims) - 0.1]        # drop a clip that sounds unlike the rest
        centre = keep.mean(0)
        centre /= np.linalg.norm(centre)
        # Leave-one-out: how similar a new clip of yours is to the print, so the threshold fits you.
        loo = []
        for i in range(len(keep)):
            rest = np.delete(keep, i, axis=0).mean(0)
            loo.append(float(keep[i] @ (rest / np.linalg.norm(rest))))
        threshold = float(np.clip(min(loo) - 0.08, 0.55, 0.8)) if len(loo) >= 3 else cls.DEFAULT_THRESHOLD
        vid = cls(centre.astype(np.float32), threshold, enc)
        if save:
            vid.save(clips=len(keep), self_similarity=[round(x, 3) for x in loo])
        return vid

    def save(self, **meta) -> None:
        STORE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STORE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 1, "encoder": "chatterbox-ve-256", "at": time.time(),
                                   "threshold": self.threshold, "print": [round(float(x), 6) for x in self.print],
                                   **meta}), encoding="utf-8")
        os.replace(tmp, STORE)

    @classmethod
    def load(cls) -> "VoiceID | None":
        try:
            d = json.loads(STORE.read_text(encoding="utf-8"))
            return cls(np.asarray(d["print"], np.float32), float(d["threshold"]))
        except Exception:
            return None

    @staticmethod
    def forget() -> None:
        try:
            STORE.unlink()
        except FileNotFoundError:
            pass

    def check(self, wav: np.ndarray) -> tuple[float, bool | None]:
        """(similarity, is_you). is_you is None when the utterance is too short to tell (under ~1 s)."""
        if len(wav) < SR * 1.0:
            return 0.0, None
        e = self.enc.embed(wav)
        if e is None:
            return 0.0, None
        s = float(e @ self.print)
        return s, s >= self.threshold
