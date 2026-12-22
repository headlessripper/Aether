"""Aether's long-term memory (Stage 6), ported from Alpha's Memory Engine Gen 1 and reworked for an
assistant on a PC.

From Alpha:
  * hybrid recall: one ranked list fusing meaning (embedding cosine), association (shared concepts,
    with one hop of spreading activation), and recency (Ebbinghaus forgetting curve)
  * retrieval strengthens a memory (the spacing effect), so what you use stays reachable
  * forgetting only fades what was captured in passing, never what you asked it to remember
  * the numpy MiniLM embedder (no PyTorch); a hashing embedder when the model isn't installed
Left out: Alpha's mood-congruent recall (Aether has no emotional state) and its learned-from-reading
stores.

What gets remembered:
  * "remember that ...": a pinned note, kept until you delete it
  * things you say about yourself ("my name is", "I prefer", "my sister is ...")
  * each answered question, briefly, so "what did I ask you yesterday about the printer" works
Everything is in one SQLite file in Aether's data folder; Studio lists it and can delete any of it.
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Zashiron" / "Aether"
MODELS = Path(__file__).resolve().parents[1] / "models"

W_SEM, W_ASSOC, W_REC = 0.55, 0.25, 0.20
HALFLIFE_S = 7 * 86400          # a week at strength 1; recall lengthens it
FADED = 0.15                    # retention under this counts as faded
MIN_AGE_S = 3 * 86400

KINDS = {"note": "You asked me to remember", "about_you": "About you", "conversation": "Conversation"}

STOP = set("""a an the and or but if then so to of in on at by for with from about as is are was were be been being am
i me my mine you your yours he she it we they them his her its our their this that these those there here what which who
whom whose when where why how do does did done have has had having not no yes can could would should will shall may might
must just very really also too more most some any all each every than into out up down over under again once only own same
other such few both nor off s t don now please thanks thank okay ok hey aether""".split())
WORD = re.compile(r"[a-z0-9][a-z0-9'+#.-]*[a-z0-9+#]|[a-z0-9]")

REMEMBER = re.compile(r"^\s*(?:please\s+)?(?:remember|don't forget|do not forget|note|make a note|keep in mind)"
                      r"(?:\s+(?:that|this|:))?\s*[,:]?\s+(?P<what>.{3,})$", re.I)
ABOUT_ME = re.compile(
    r"\b(?:my (?:name|birthday|email|phone number|address|job|favou?rite \w+|(?:wife|husband|partner|son|daughter|"
    r"mother|mum|mom|father|dad|brother|sister|friend|boss|manager|dog|cat|kid|child|children|team)(?:'s name)?) "
    r"(?:is|are)\b|\bcall me\b|\bi(?:'m| am) (?:a|an|the) \w+|\bi (?:live|work|study) (?:in|at|for|as)\b|"
    r"\bi (?:prefer|always|never|usually|hate|love|like|don't like|use)\b)", re.I)
QUESTIONY = re.compile(r"\?\s*$|^\s*(?:what|who|where|when|why|how|do|does|did|can|could|would|is|are)\b", re.I)


def concepts(text: str) -> set[str]:
    out = set()
    for w in WORD.findall(text.lower()):
        w = w.strip("'.")
        if len(w) < 2 or w in STOP:
            continue
        for suf in ("'s", "ing", "ies", "es", "s"):   # crude stemming: printers/printer, emails/email
            if w.endswith(suf) and len(w) - len(suf) >= 3:
                w = w[: -len(suf)] + ("y" if suf == "ies" else "")
                break
        out.add(w)
    return out


# ---------------------------------------------------------------- embedders
class HashingEmbedder:
    """Dependency-free fallback (Alpha's): hashed bag of words. Matches shared words, not meaning."""
    name = "hash-256"
    floor = 0.25

    def embed(self, text: str) -> np.ndarray:
        v = np.zeros(256, np.float32)
        for tok in concepts(text):
            h = 0
            for ch in tok:
                h = (h * 131 + ord(ch)) & 0xFFFFFFFF
            v[h % 256] += 1.0 + math.log(1 + len(tok))
        n = float(np.linalg.norm(v))
        return v / n if n else v


def _erf(x):
    s, a = np.sign(x), np.abs(x)
    t = 1.0 / (1.0 + 0.3275911 * a)
    return s * (1.0 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * np.exp(-a * a))


def _ln(x, w, b, eps):
    mu = x.mean(-1, keepdims=True)
    return (x - mu) / np.sqrt(((x - mu) ** 2).mean(-1, keepdims=True) + eps) * w + b


class MiniLMEmbedder:
    """all-MiniLM-L6-v2 in numpy (Alpha's NumpyBertEmbedder): 384-d, mean pooling, L2."""
    floor = 0.35

    def __init__(self, folder: Path):
        from tokenizers import Tokenizer

        import speaker  # its safetensors reader, so the safetensors package isn't needed
        cfg = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        raw = speaker._load_safetensors(folder / "model.safetensors")
        self.w = {(k[5:] if k.startswith("bert.") else k): v for k, v in raw.items()}
        self.layers, self.heads = int(cfg["num_hidden_layers"]), int(cfg["num_attention_heads"])
        self.dim, self.eps = int(cfg["hidden_size"]), float(cfg.get("layer_norm_eps", 1e-12))
        self.tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tok.no_padding()
        self.tok.enable_truncation(128)
        self.name = "minilm-" + folder.name

    def _lin(self, x, n):
        return x @ self.w[n + ".weight"].T + self.w[n + ".bias"]

    def embed(self, text: str) -> np.ndarray:
        ids = self.tok.encode(text).ids
        w, n = self.w, len(ids)
        x = w["embeddings.word_embeddings.weight"][ids] + w["embeddings.position_embeddings.weight"][:n] + w["embeddings.token_type_embeddings.weight"][0]
        x = _ln(x, w["embeddings.LayerNorm.weight"], w["embeddings.LayerNorm.bias"], self.eps)
        h, d = self.heads, self.dim // self.heads
        for i in range(self.layers):
            p = f"encoder.layer.{i}."
            q, k, v = (self._lin(x, p + f"attention.self.{m}").reshape(n, h, d).transpose(1, 0, 2) for m in ("query", "key", "value"))
            att = q @ k.transpose(0, 2, 1) / math.sqrt(d)
            att = np.exp(att - att.max(-1, keepdims=True))
            att /= att.sum(-1, keepdims=True)
            ctx = (att @ v).transpose(1, 0, 2).reshape(n, self.dim)
            x = _ln(x + self._lin(ctx, p + "attention.output.dense"), w[p + "attention.output.LayerNorm.weight"], w[p + "attention.output.LayerNorm.bias"], self.eps)
            mid = self._lin(x, p + "intermediate.dense")
            mid = 0.5 * mid * (1.0 + _erf(mid / math.sqrt(2.0)))
            x = _ln(x + self._lin(mid, p + "output.dense"), w[p + "output.LayerNorm.weight"], w[p + "output.LayerNorm.bias"], self.eps)
        v = x.mean(0)
        return (v / max(float(np.linalg.norm(v)), 1e-12)).astype(np.float32)


def default_embedder():
    for folder in (MODELS / "embed" / "all-MiniLM-L6-v2", LOCAL / "models" / "all-MiniLM-L6-v2"):
        if (folder / "model.safetensors").exists() and (folder / "tokenizer.json").exists():
            try:
                return MiniLMEmbedder(folder)
            except Exception:
                pass
    return HashingEmbedder()


# ---------------------------------------------------------------- the store
@dataclass
class Hit:
    id: int
    kind: str
    text: str
    created: float
    score: float
    semantic: float
    association: float
    recency: float


class LongTermMemory:
    def __init__(self, path: Path | None = None, embedder=None):
        self.path = path or LOCAL / "memory.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.emb = embedder or default_embedder()
        self.lock = threading.Lock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=10.0)
        self.db.execute("""CREATE TABLE IF NOT EXISTS memories (id INTEGER PRIMARY KEY, created REAL, kind TEXT,
            text TEXT, source TEXT, embedding BLOB, embedder TEXT, strength REAL DEFAULT 1, last_accessed REAL,
            recall_count INTEGER DEFAULT 0, pinned INTEGER DEFAULT 0)""")
        self.db.commit()

    # -- writing
    def add(self, text: str, kind: str = "note", source: str = "", pinned: bool | None = None) -> int | None:
        text = re.sub(r"\s+", " ", (text or "").strip())
        if len(text) < 3:
            return None
        now = time.time()
        with self.lock:
            for mid, old in self.db.execute("SELECT id, text FROM memories WHERE kind=?", (kind,)).fetchall():
                if old.lower() == text.lower():     # said again: reinforce instead of duplicating
                    self.db.execute("UPDATE memories SET strength=strength+1, last_accessed=? WHERE id=?", (now, mid))
                    self.db.commit()
                    return mid
            e = self.emb.embed(text).astype(np.float32)
            cur = self.db.execute(
                "INSERT INTO memories (created, kind, text, source, embedding, embedder, strength, last_accessed, pinned) VALUES (?,?,?,?,?,?,?,?,?)",
                (now, kind, text, source, e.tobytes(), self.emb.name, 2.0 if kind != "conversation" else 0.5, now,
                 int(kind == "note" if pinned is None else pinned)))
            self.db.commit()
            return cur.lastrowid

    def observe(self, user_text: str, answer: str = "", source: str = "") -> list[str]:
        """Called with each question and its answer: keeps what's worth keeping. Returns what was noted."""
        noted = []
        for sentence in re.split(r"(?<=[.!?])\s+", user_text.strip()):
            if ABOUT_ME.search(sentence) and not QUESTIONY.search(sentence) and len(sentence) < 240:
                self.add(sentence.rstrip(".!") + ".", "about_you", source)
                noted.append(sentence)
        if answer and len(user_text) > 8 and not REMEMBER.match(user_text):
            a = answer if len(answer) < 220 else answer[:217].rsplit(" ", 1)[0] + "…"
            self.add(f"Asked: {user_text.strip()} | Answered: {a}", "conversation", source)
        return noted

    def delete(self, mid: int) -> None:
        with self.lock:
            self.db.execute("DELETE FROM memories WHERE id=?", (int(mid),))
            self.db.commit()

    def forget_matching(self, query: str) -> list[str]:
        """'Forget that my sister lives in Leeds': deletes the closest notes/facts (not conversations)."""
        hits = [h for h in self.recall(query, k=3, kinds=("note", "about_you"), reinforce=False) if h.semantic >= self.emb.floor + 0.15 or h.association >= 0.6]
        for h in hits[:1]:
            self.delete(h.id)
        return [h.text for h in hits[:1]]

    def clear(self) -> None:
        with self.lock:
            self.db.execute("DELETE FROM memories")
            self.db.commit()

    def prune(self, now: float | None = None) -> int:
        """Drop faded passing memories (never notes): old, unrecalled, retention under FADED."""
        now = now or time.time()
        gone = []
        for mid, strength, last, count, pinned, kind in self.db.execute(
                "SELECT id, strength, last_accessed, recall_count, pinned, kind FROM memories").fetchall():
            if pinned or kind == "note":
                continue
            if now - last > MIN_AGE_S and count <= 1 and self._retention(strength, last, now) < FADED:
                gone.append(mid)
        with self.lock:
            self.db.executemany("DELETE FROM memories WHERE id=?", [(g,) for g in gone])
            self.db.commit()
        return len(gone)

    # -- reading
    @staticmethod
    def _retention(strength: float, last: float, now: float) -> float:
        return math.exp(-max(0.0, now - last) / (HALFLIFE_S * max(0.1, strength)))

    def all(self) -> list[dict]:
        rows = self.db.execute("SELECT id, created, kind, text, source, recall_count, pinned FROM memories ORDER BY created DESC").fetchall()
        return [{"id": r[0], "created": r[1], "kind": r[2], "text": r[3], "source": r[4], "recalled": r[5], "pinned": bool(r[6])} for r in rows]

    def recall(self, cue: str, k: int = 4, kinds: tuple = ("note", "about_you", "conversation"),
               reinforce: bool = True, now: float | None = None) -> list[Hit]:
        """Memories relevant to `cue`, best first; only ones that clear the relevance bar."""
        now = now or time.time()
        rows = self.db.execute(
            f"SELECT id, kind, text, created, embedding, embedder, strength, last_accessed FROM memories WHERE kind IN ({','.join('?' * len(kinds))})",
            kinds).fetchall()
        if not rows or not cue.strip():
            return []
        q = self.emb.embed(cue)
        stale = [(r[0], r[2]) for r in rows if r[5] != self.emb.name]
        if stale:   # the embedder changed (e.g. MiniLM got installed): re-embed once
            with self.lock:
                for mid, text in stale:
                    self.db.execute("UPDATE memories SET embedding=?, embedder=? WHERE id=?", (self.emb.embed(text).tobytes(), self.emb.name, mid))
                self.db.commit()
            return self.recall(cue, k, kinds, reinforce, now)
        M = np.stack([np.frombuffer(r[4], np.float32) for r in rows])
        sem = np.clip(M @ q, 0.0, 1.0)

        # association: concepts shared with the cue (idf-weighted), plus one hop of spreading activation
        # through concepts that co-occur with the cue's in other memories (Alpha's graph recall, flattened)
        cs = [concepts(r[2]) for r in rows]
        df: dict[str, int] = {}
        for c in cs:
            for w in c:
                df[w] = df.get(w, 0) + 1
        idf = {w: math.log(1 + len(rows) / n) for w, n in df.items()}
        cue_c = concepts(cue)
        direct = np.array([sum(idf.get(w, 0) for w in c & cue_c) for c in cs])
        spread = set()
        for c, d in zip(cs, direct):
            if d > 0:
                spread |= c - cue_c
        hop = np.array([0.3 * sum(idf.get(w, 0) for w in c & spread) for c in cs])
        cue_w = sum(idf.get(w, math.log(1 + len(rows))) for w in cue_c) or 1.0
        assoc = np.clip((direct + np.minimum(hop, direct + 0.5)) / cue_w, 0.0, 1.0)

        rec = np.array([self._retention(r[6], r[7], now) for r in rows])
        score = W_SEM * sem + W_ASSOC * assoc + W_REC * rec
        relevant = (sem >= self.emb.floor) | (assoc >= 0.5)
        order = [i for i in np.argsort(-score) if relevant[i]][:k]
        hits = [Hit(rows[i][0], rows[i][1], rows[i][2], rows[i][3], round(float(score[i]), 3), round(float(sem[i]), 3),
                    round(float(assoc[i]), 3), round(float(rec[i]), 3)) for i in order]
        if reinforce and hits:   # the spacing effect: what gets used stays reachable longer
            with self.lock:
                self.db.executemany("UPDATE memories SET strength=MIN(strength+0.5, 20), recall_count=recall_count+1, last_accessed=? WHERE id=?",
                                    [(now, h.id) for h in hits])
                self.db.commit()
        return hits


def when(t: float, now: float | None = None) -> str:
    d = (now or time.time()) - t
    if d < 3600:
        return "just now"
    if d < 86400:
        return "today"
    if d < 2 * 86400:
        return "yesterday"
    if d < 14 * 86400:
        return f"{int(d // 86400)} days ago"
    return time.strftime("%d %b %Y", time.localtime(t))


_YOU = [(r"\bI am\b|\bI'm\b", "you are"), (r"\bI was\b", "you were"), (r"\bI've\b", "you have"), (r"\bI'll\b", "you will"),
        (r"\bI'd\b", "you would"), (r"\bmyself\b", "yourself"), (r"\bmine\b", "yours"), (r"\bmy\b", "your"), (r"\bme\b", "you"),
        (r"\bI\b", "you")]


def to_second_person(text: str) -> str:
    """The user's own words as the assistant should read them: "my sister" -> "your sister"."""
    for pat, rep in _YOU:
        text = re.sub(pat, lambda m, r=rep: r.capitalize() if m.group(0)[0].isupper() and m.start() == 0 else r, text, flags=re.I)
    return text[:1].upper() + text[1:]


def for_prompt(hits: list[Hit]) -> str:
    """The memories as a short block for the system prompt, in second person ("your sister")."""
    if not hits:
        return ""
    lines = []
    for h in hits:
        text = h.text if h.kind == "conversation" else to_second_person(h.text)
        lines.append(f"- ({KINDS.get(h.kind, h.kind).lower()}, {when(h.created)}) {text}")
    return ("\nWhat you remember about the user (\"you\" below is the user). Use it only if it's relevant; "
            "don't mention it otherwise:\n" + "\n".join(lines))
