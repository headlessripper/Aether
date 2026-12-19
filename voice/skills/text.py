"""Shared text helpers for retrieval: chunking and ranking passages against a question."""
from __future__ import annotations

import math
import re
from collections import Counter

_WORD = re.compile(r"[\w$€£%.,/-]+", re.UNICODE)
_STOP = set("the a an and or of to in on for with is are was were be been it this that as at by from "
            "what which who where when how do does did i you we they he she my your our".split())


def words(text: str) -> list[str]:
    return [w.strip(".,").lower() for w in _WORD.findall(text) if w.strip(".,").lower() not in _STOP]


def chunks(text: str, size: int = 900, overlap: int = 150) -> list[str]:
    """Paragraph-aware chunks of about `size` characters."""
    paras = [p.strip() for p in re.split(r"\n\s*\n|\r\n\s*\r\n", text) if p.strip()]
    out, cur = [], ""
    for p in paras:
        while len(p) > size:
            out.append((cur + "\n" + p[:size]).strip())
            cur, p = "", p[size - overlap:]
        if len(cur) + len(p) > size and cur:
            out.append(cur.strip())
            cur = cur[-overlap:]
        cur += "\n" + p
    if cur.strip():
        out.append(cur.strip())
    return out


def best_chunks(text: str, question: str, k: int = 4) -> list[dict]:
    """BM25 over the document's own chunks: the passages most likely to answer the question."""
    cs = chunks(text)
    if not cs:
        return []
    q = set(words(question))
    docs = [Counter(words(c)) for c in cs]
    n = len(cs)
    avg = sum(sum(d.values()) for d in docs) / n or 1
    df = Counter(t for d in docs for t in set(d))
    scored = []
    for i, d in enumerate(docs):
        length = sum(d.values()) or 1
        s = 0.0
        for t in q:
            if t in d:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * d[t] * 2.2 / (d[t] + 1.2 * (0.25 + 0.75 * length / avg))
        # Earlier passages state the main facts; reference lists and footers sit at the end.
        refs = len(re.findall(r"Retrieved|Archived|\^|↑|doi:|ISBN", cs[i]))
        s = s * (1.15 - 0.3 * i / n) - 0.4 * refs
        scored.append((s, i))
    scored.sort(reverse=True)
    top = sorted(scored[:k], key=lambda x: x[1]) if scored[0][0] > 0 else [(0.0, i) for i in range(min(k, n))]
    return [{"text": cs[i][:1200], "score": round(s, 2)} for s, i in top]
