"""Vocabulary: names and terms the recogniser gets wrong, put right with care.

Speech recognisers write unfamiliar names as whatever they sound like: "Etha", "Kakoro",
"Zash Iron", "open box". Each known term has a sound-alike key; spans of one to three words in a
transcript are compared with it. The rule that keeps this honest:

  - A span that isn't ordinary English ("Etha", "Kakoro", "Zash Iron") is replaced when it sounds
    like a term.
  - A span of real words ("ether", "either", "open box", "rest") is replaced only with evidence:
    the user is addressing Aether ("Hey Ether", "Good morning, Either") or the term's context
    words are nearby ("voice", "model", "speech" for OpenVox). "Ether is a colourless liquid"
    stays as it is.

Text correction can't recover a word the recogniser never heard at all; that needs a better
acoustic model (see bench/stt_bench.py). Terms: built in below, plus the user's own list in
voice-vocab.json (Aether's data folder): [{"term": "Siobhan", "context": ["meeting"]}, ...].
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

USER = Path(os.environ.get("LOCALAPPDATA", ".")) / "Zashiron" / "Aether" / "voice-vocab.json"

TERMS = [
    {"term": "Aether", "context": ["assistant", "app", "read", "voice", "openvox", "zashiron", "studio"], "address": True},
    {"term": "OpenVox", "context": ["voice", "voices", "model", "speech", "tts", "stt", "settings", "engine", "aether"]},
    {"term": "Zashiron", "context": ["released", "company", "aether", "openvox", "build"]},
    {"term": "Kokoro", "context": ["voice", "model", "speech", "tts", "openvox"]},
    {"term": "Needle", "context": ["routes", "router", "model", "commands"], "common": True},
    {"term": "Whistle", "context": ["transcribes", "transcription", "speech", "model", "audio"], "common": True},
    {"term": "Rust", "context": ["core", "code", "crate", "cargo", "compiler", "language"], "common": True},
]
# Ordinary words that sound like a term: these change only with evidence (address or context).
COMMON = set("""either ether other rest open box boxes cocoa coco needle whistle rust iron ash
a the of and or to in on at for it is be as an are was were has have had this that""".split())
GREETING = re.compile(r"(?:^|[.!?]\s*)(?:hey|hi|hello|ok|okay|yo|good (?:morning|afternoon|evening)|thanks|thank you)[\s,]*$", re.I)


def sound(s: str) -> str:
    """A rough sound-alike key: similar consonants merged, vowels after the first dropped."""
    s = re.sub(r"[^a-z]", "", s.lower())
    for a, b in (("ph", "f"), ("ck", "k"), ("sh", "s"), ("th", "t"), ("gh", ""), ("wh", "w"), ("x", "ks"), ("q", "k"),
                 ("c", "k"), ("z", "s"), ("d", "t"), ("g", "k"), ("v", "p"), ("f", "p"), ("b", "p")):
        s = s.replace(a, b)
    if not s:
        return ""
    head = "a" if s[0] in "aeiouy" else s[0]
    rest = re.sub(r"[aeiouyhw]", "", s[1:])
    out = head
    for ch in rest:
        if ch != out[-1]:
            out += ch
    return out


def _dist(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


class Vocabulary:
    def __init__(self):
        self.terms = list(TERMS)
        self.heard_as: dict[str, str] = {}   # exact corrections you made: "pria" -> "Priya"
        for t in user_terms():
            if t.get("term"):
                self.terms.append({"term": t["term"], "context": [c.lower() for c in t.get("context", [])]})
                for h in t.get("heard_as", []):
                    self.heard_as[h.lower()] = t["term"]
        for t in self.terms:
            t["key"] = sound(t["term"])
            t["words"] = len(re.findall(r"[A-Z][a-z]+|[a-z]+", t["term"])) or 1

    def fix(self, text: str) -> str:
        if not text:
            return text
        for heard, term in self.heard_as.items():  # your own corrections first, exactly as you made them
            text = re.sub(rf"(?<![A-Za-z']){re.escape(heard)}(?![A-Za-z'])", term, text, flags=re.I)
        from spell import known
        tokens = list(re.finditer(r"[A-Za-z']+", text))
        lower = [m.group(0).lower() for m in tokens]
        is_known = [known(w) for w in lower]
        cands = []  # (distance, -words, start, n, term)
        for n in (1, 2, 3):
            for i in range(len(tokens) - n + 1):
                span = lower[i:i + n]
                joined = "".join(span)
                if n > 1 and re.search(r"[^\sA-Za-z']", text[tokens[i].end():tokens[i + n - 1].start()]):
                    continue  # never across punctuation: "Etha, read" is two things
                k = sound(joined)
                ordinary = all(is_known[i:i + n])
                for t in self.terms:
                    if joined == re.sub(r"[^a-z]", "", t["term"].lower()):
                        if n == 1:
                            continue  # already right (casing aside)
                        cands.append((-1, -n, i, n, t["term"]))  # split apart: "Zash Iron", "open vox"
                        continue
                    tk = t["key"]
                    if len(tk) < 2 or not k or not (0.6 <= len(joined) / len(t["term"]) <= 1.6):
                        continue
                    d = _dist(k, tk)
                    if ordinary:
                        # Real words: only an exact sound match, short span, and evidence.
                        if d or n > 2 or len(tk) < 3 or not self._evidence(t, text, tokens, lower, i, n):
                            continue
                    else:
                        if d > (0 if len(tk) <= 2 else 1 if len(tk) <= 4 else 2):
                            continue
                        if n > 1:
                            # Joining words must sound closer to the term than any unknown word alone,
                            # or "Etha this" would swallow "this".
                            alone = min((_dist(sound(lower[j]), tk) for j in range(i, i + n) if not is_known[j]), default=99)
                            if d >= alone:
                                continue
                    cands.append((d, -n, i, n, t["term"]))
        taken = [False] * len(tokens)
        repl = []
        for d, _, i, n, term in sorted(cands):
            if any(taken[i:i + n]):
                continue
            for j in range(i, i + n):
                taken[j] = True
            repl.append((tokens[i].start(), tokens[i + n - 1].end(), term))
        for a, b, term in sorted(repl, reverse=True):
            text = text[:a] + term + text[b:]
        return text

    @staticmethod
    def _evidence(t: dict, text: str, tokens, lower, i: int, n: int) -> bool:
        if t.get("address"):
            before = text[:tokens[i].start()]
            after = text[tokens[i + n - 1].end():]
            if GREETING.search(before):
                return True                                   # "Hey Ether", "Good morning, Either"
            if i == 0 and re.match(r"\s*[,!?]", after):
                return True                                   # "Either, stop talking."
            if re.search(r",\s*$", before) and re.match(r"\s*[,.!?]", after):
                return True                                   # "..., Either, what's ..."
        near = set(lower[max(0, i - 6):i] + lower[i + n:i + n + 6])
        return bool(near & set(t["context"]))


_vocab: Vocabulary | None = None


def user_terms() -> list[dict]:
    try:
        data = json.loads(USER.read_text(encoding="utf-8"))
        return [t for t in data if isinstance(t, dict)]
    except Exception:
        return []


def _save(terms: list[dict]) -> None:
    global _vocab
    USER.parent.mkdir(parents=True, exist_ok=True)
    tmp = USER.with_suffix(".tmp")
    tmp.write_text(json.dumps(terms, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, USER)
    _vocab = None  # rebuilt on next use


def add_term(term: str, heard_as: str = "", context: list[str] | None = None) -> None:
    """Adds a word or name of yours; `heard_as` is how the recogniser wrote it, fixed exactly from now on."""
    term = term.strip()
    if not term:
        return
    terms = user_terms()
    t = next((t for t in terms if t.get("term", "").lower() == term.lower()), None)
    if t is None:
        t = {"term": term, "context": [], "heard_as": []}
        terms.append(t)
    if heard_as and heard_as.lower() != term.lower() and heard_as.lower() not in [h.lower() for h in t.setdefault("heard_as", [])]:
        t["heard_as"].append(heard_as)
    for c in context or []:
        if c.lower() not in t.setdefault("context", []):
            t["context"].append(c.lower())
    _save(terms)


def remove_term(term: str) -> None:
    _save([t for t in user_terms() if t.get("term", "").lower() != term.strip().lower()])


_mtime = 0.0


def fix(text: str) -> str:
    global _vocab, _mtime
    try:
        m = USER.stat().st_mtime
    except OSError:
        m = 0.0
    if _vocab is None or m != _mtime:  # Studio edits the word list while voice mode runs
        _vocab, _mtime = Vocabulary(), m
    return _vocab.fix(text)
