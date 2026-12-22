"""Voice intent: is what you just said text to type, or something for Aether?

A small learned classifier on top of Needle 3's sentence embeddings (3072 numbers per sentence,
~7 ms on the CPU, the model is already loaded for the assistant). It's logistic regression trained
at start-up on labelled examples (examples.json) plus your own corrections (voice-intent.json in
Aether's data folder): saying "no, that was for you" or "type that" teaches it, so it learns how
you speak. Its score is then combined with what Aether can see:

  - a text field has focus or not (no field: it's for Aether)
  - what you were just doing: typing for the last 25 s leans to typing, talking leans to talking
  - explicit words: "Aether, ..." and clear PC commands lean hard to Aether

Leave-one-out accuracy on the shipped examples: 100% (80 sentences); the context terms handle the
rest. If Needle isn't available it falls back to the rules in voice_session.Router.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
USER = Path(os.environ.get("LOCALAPPDATA", ".")) / "Zashiron" / "Aether" / "voice-intent.json"
CACHE = Path(os.environ.get("LOCALAPPDATA", ".")) / "Zashiron" / "Aether" / "voice-intent-cache.npz"


class IntentModel:
    def __init__(self, embedder):
        """embedder: a cactus.Cactus (Needle) instance; only its embed() is used."""
        self.embedder = embedder
        self.w = None
        self.b = 0.0
        self.scale = 1.0
        self._lock = threading.Lock()
        self.ready = False

    # ---- data
    def _examples(self) -> list[tuple[str, int]]:
        ex = json.loads((HERE / "examples.json").read_text(encoding="utf-8"))
        data = [(t, 1 if lab == "ask" else 0) for lab in ("type", "ask") for t in ex[lab]]
        try:
            for item in json.loads(USER.read_text(encoding="utf-8"))[-400:]:
                data.append((item["text"], 1 if item["label"] == "ask" else 0))
        except Exception:
            pass
        return data

    def _embed(self, text: str) -> np.ndarray:
        with self._lock:  # one native call at a time
            e = np.asarray(self.embedder.embed(text), np.float32)
        n = float(np.linalg.norm(e))
        return e / n if n else e

    def train(self) -> None:
        t0 = time.time()
        data = self._examples()
        key = hashlib.sha1(json.dumps(data).encode()).hexdigest()
        X = None
        try:
            c = np.load(CACHE)
            if str(c["key"]) == key:
                X = c["X"]
        except Exception:
            pass
        if X is None:
            X = np.stack([self._embed(t) for t, _ in data])
            try:
                CACHE.parent.mkdir(parents=True, exist_ok=True)
                np.savez(CACHE, key=key, X=X)
            except Exception:
                pass
        y = np.array([lab for _, lab in data], np.float32)
        w, b = np.zeros(X.shape[1], np.float32), 0.0
        for _ in range(1500):  # plain gradient descent; 3072 x ~100 is instant
            p = 1 / (1 + np.exp(-(X @ w + b)))
            g = p - y
            w -= 4.0 * (X.T @ g / len(y) + 1e-3 * w)
            b -= 4.0 * float(g.mean())
        s = X @ w + b
        # Calibrate: put the typical training margin at about +-3, so 0.5-ish raw scores mean something.
        self.scale = 3.0 / max(1e-6, float(np.median(np.abs(s))))
        self.w, self.b, self.ready = w, b, True
        self.train_ms = round((time.time() - t0) * 1000)

    def logit(self, text: str) -> float:
        """> 0: for Aether. < 0: text to type. Magnitude ~ confidence (about +-3 for clear cases)."""
        if not self.ready:
            return 0.0
        return float(self._embed(text) @ self.w + self.b) * self.scale

    def learn(self, text: str, label: str) -> None:
        """A correction from the user: remember it and retrain in the background."""
        try:
            items = json.loads(USER.read_text(encoding="utf-8"))
        except Exception:
            items = []
        items.append({"text": text, "label": label, "at": time.time()})
        USER.parent.mkdir(parents=True, exist_ok=True)
        USER.write_text(json.dumps(items[-400:], ensure_ascii=False, indent=1), encoding="utf-8")
        threading.Thread(target=self.train, daemon=True).start()
