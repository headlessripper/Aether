"""The web, through Aether's own browser (see browser.py): search and read pages without any
API key. Search reads the best pages too, so one call usually holds the answer.
The only network use in Aether. Turn it off with "allow_web": false in settings."""
from __future__ import annotations

import html
import json
import os
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import skill
from .browser import Browser, is_challenge
from .text import best_chunks

APP_UA = "AetherAssistant/0.1 (Windows desktop assistant; local agent)"

def _allowed() -> bool:
    try:
        s = json.loads((Path(os.environ["APPDATA"]) / "Zashiron/Aether/settings.json").read_text(encoding="utf-8"))
        return s.get("allow_web", True)
    except Exception:
        return True


def _json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": APP_UA})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def _instant(query: str) -> list[dict]:
    """DuckDuckGo's Instant Answer API: a sourced summary for well-known things."""
    d = _json("https://api.duckduckgo.com/?" + urllib.parse.urlencode({"q": query, "format": "json", "no_html": 1, "skip_disambig": 1}))
    out = []
    if d.get("AbstractText"):
        out.append({"title": d.get("Heading", ""), "url": d.get("AbstractURL", ""), "snippet": d["AbstractText"], "source": d.get("AbstractSource", "")})
    if d.get("Answer"):
        out.append({"title": "Answer", "url": "", "snippet": str(d["Answer"])})
    return out


def _news(query: str, limit: int) -> list[dict]:
    """Google News' public RSS feed, for anything recent."""
    import xml.etree.ElementTree as ET
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"})
    req = urllib.request.Request(url, headers={"User-Agent": APP_UA})
    with urllib.request.urlopen(req, timeout=10) as r:
        root = ET.fromstring(r.read())
    out = []
    for item in root.iter("item"):
        out.append({"title": item.findtext("title", ""), "url": item.findtext("link", ""),
                    "snippet": item.findtext("pubDate", ""), "source": (item.find("source").text if item.find("source") is not None else "")})
        if len(out) >= limit:
            break
    return out


def _wikipedia(query: str, limit: int) -> list[dict]:
    url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "list": "search", "srsearch": query, "srlimit": limit, "format": "json", "utf8": 1})
    data = _json(url)
    strip = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()
    return [{"title": x["title"], "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(x["title"].replace(" ", "_")),
             "snippet": strip(x.get("snippet"))} for x in data.get("query", {}).get("search", [])]


def _read(url: str, question: str, k: int = 3) -> dict:
    data = Browser.get().page(url) or {}
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", data.get("text") or "").strip()
    if is_challenge(text) and len(text) < 3000:
        return {"url": url, "error": "This site asked to verify a human visitor, so Aether can't read it."}
    return {"url": data.get("url", url), "title": (data.get("title") or "").strip(),
            "passages": best_chunks(text, question, k=k) if text else []}


@skill(risk="read")
def web_search(query: str, recent: bool = False, limit: int = 6, read_top: int = 2) -> dict:
    """Search the web and read the best results. Use for facts, people, places, news, prices,
    how-tos and anything not on this PC. Returns results and passages from the top pages.

    Args:
        query: What to search for.
        recent: True for news and anything that changes often (this week's events, prices, scores).
        limit: Number of results (default 6).
        read_top: How many top pages to read for the answer (default 2, 0 for results only).
    """
    if not _allowed():
        return {"error": "Web access is turned off in Aether's settings."}
    limit = max(1, min(int(limit or 6), 10))
    # Sources meant for programs, no key needed. Search engines block automated browsers, and
    # Aether doesn't try to get around that.
    sources = [("news", lambda: _news(query, limit))] if recent else []
    sources += [("instant answer", lambda: _instant(query)), ("wikipedia", lambda: _wikipedia(query, limit))]
    if not recent:
        sources.append(("news", lambda: _news(query, 3)))
    results, used = [], []
    with ThreadPoolExecutor(len(sources)) as pool:
        for (name, _), fut in zip(sources, [pool.submit(f) for _, f in sources]):
            try:
                got = fut.result()
            except Exception:
                got = []
            if got:
                used.append(name)
                results += got
    seen, unique = set(), []
    for r in results:
        key = r.get("url") or r.get("snippet")
        if key and key not in seen:
            seen.add(key)
            unique.append(r)
    results = unique[: limit + 2]
    if not results:
        return {"error": "Nothing came back from the web for that. Try different words."}
    out = {"results": results, "searched_with": ", ".join(used)}
    n = max(0, min(int(read_top or 0), 3))
    # News links go through Google's consent page, which Aether must not accept for the user:
    # their headline, source and date are the result.
    pages = [r for r in results if r.get("url", "").startswith("http") and "news.google." not in r["url"]][:n]
    if pages:
        with ThreadPoolExecutor(len(pages)) as pool:
            read = list(pool.map(lambda r: _read(r["url"], query, k=2), pages))
        out["top_pages"] = [p for p in read if p.get("passages")]
    return out


@skill(risk="read")
def read_web_page(url: str, question: str = "") -> dict:
    """Read a web page's main text in Aether's browser. With a question, returns only the
    passages that answer it.

    Args:
        url: The page address (from web_search).
        question: Optional: what you want to know from the page.
    """
    if not _allowed():
        return {"error": "Web access is turned off in Aether's settings."}
    if not url.startswith(("http://", "https://")):
        return {"error": "Only http and https pages can be read."}
    return _read(url, question or url, k=4)
