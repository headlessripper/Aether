"""Files on this PC: find them, open them, and read or answer questions from them without
opening any app. Search uses the Windows Search index (already kept up to date by Windows,
including file contents), with a bounded folder walk when the index is off."""
from __future__ import annotations

import os
import re
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from . import skill
from .text import best_chunks

HOME = Path.home()
KINDS = {"document": "document", "documents": "document", "image": "picture", "picture": "picture", "photo": "picture",
         "video": "video", "music": "music", "audio": "music", "folder": "folder", "presentation": "document",
         "spreadsheet": "document", "pdf": "document", "email": "email"}
TEXT_EXT = {".txt", ".md", ".csv", ".json", ".log", ".py", ".rs", ".ts", ".tsx", ".js", ".html", ".css", ".xml", ".yaml",
            ".yml", ".toml", ".ini", ".bat", ".ps1", ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rtf", ".srt"}


def _sql_text(s: str) -> str:
    return re.sub(r"[\"'%;\[\]]", " ", s).strip()


def _index_search(query: str, kind: str, folder: str, days: int, limit: int) -> list[dict] | None:
    try:
        import win32com.client
        conn = win32com.client.Dispatch("ADODB.Connection")
        conn.Open("Provider=Search.CollatorDSO;Extended Properties='Application=Windows';")
    except Exception:
        return None
    scope = _folder(folder).as_posix()
    terms = [t for t in _sql_text(query).split() if len(t) > 1][:6]
    where = [f"SCOPE='file:{scope}'"]
    if terms:
        # Any term may match the name or the contents; results are ranked by how many match.
        where.append("(" + " OR ".join(f"System.FileName LIKE '%{t}%' OR CONTAINS(*, '\"{t}*\"')" for t in terms) + ")")
    k = KINDS.get(kind.strip().lower()) if kind else None
    if k:
        where.append(f"System.Kind = '{k}'")
    if kind.lower() in ("pdf",):
        where.append("System.FileExtension = '.pdf'")
    if kind.lower() in ("spreadsheet",):
        where.append("(System.FileExtension = '.xlsx' OR System.FileExtension = '.csv' OR System.FileExtension = '.xls')")
    if kind.lower() in ("presentation",):
        where.append("(System.FileExtension = '.pptx' OR System.FileExtension = '.ppt')")
    if days:
        since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        where.append(f"System.DateModified >= '{since}'")
    sql = (f"SELECT TOP {int(limit) * 4} System.ItemPathDisplay, System.DateModified, System.Size, System.ItemType "
           f"FROM SystemIndex WHERE {' AND '.join(where)} ORDER BY System.Search.Rank DESC, System.DateModified DESC")
    rs = win32com.client.Dispatch("ADODB.Recordset")
    try:
        rs.Open(sql, conn)
    except Exception:
        return None
    out = []
    while not rs.EOF:
        path = rs.Fields.Item("System.ItemPathDisplay").Value
        modified = rs.Fields.Item("System.DateModified").Value
        size = rs.Fields.Item("System.Size").Value
        if path and not _noise(path):
            out.append({"path": path, "modified": str(modified)[:16] if modified else "", "size_kb": round((size or 0) / 1024)})
        rs.MoveNext()
    rs.Close()
    conn.Close()
    if terms:
        # Files whose path holds more of the words come first.
        low = [t.lower() for t in terms]
        out.sort(key=lambda h: -sum(t in h["path"].lower() for t in low))
    return out[:limit]


def _walk_search(query: str, folder: str, days: int, limit: int) -> list[dict]:
    roots = [_folder(folder)] if folder else [HOME / d for d in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos")]
    terms = [t.lower() for t in query.split() if t]
    since = time.time() - days * 86400 if days else 0
    found, deadline = [], time.time() + 3.0
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("node_modules", "AppData", "__pycache__")]
            for f in filenames:
                if all(t in f.lower() for t in terms):
                    p = Path(dirpath) / f
                    st = p.stat()
                    if st.st_mtime >= since:
                        found.append({"path": str(p), "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"), "size_kb": st.st_size // 1024})
            if len(found) >= limit or time.time() > deadline:
                return found
    return found


def _folder(folder: str) -> Path:
    """'Downloads', '~/Downloads' or a full path."""
    if not folder:
        return HOME
    p = Path(folder).expanduser()
    if not p.is_absolute():
        p = HOME / folder.strip("/\\")
    return p


_NOISE = ("\\appdata\\", "\\node_modules\\", "\\site-packages\\", "\\venv\\", "\\target\\", "\\__pycache__\\", "\\.")


def _noise(path: str) -> bool:
    """Program internals (libraries, build output, hidden folders) aren't the user's files."""
    low = path.lower()
    return any(n in low for n in _NOISE)


@skill(risk="read")
def search_files(query: str = "", kind: str = "", folder: str = "", modified_within_days: int = 0, limit: int = 8) -> dict:
    """Find files on this PC by words in their name or contents.

    Args:
        query: Words to look for, e.g. "budget 2026" or "lease agreement". Leave out filler words. Can be empty when kind or folder is given.
        kind: Optional: document, spreadsheet, presentation, pdf, image, video, music or folder.
        folder: Optional folder to search in, e.g. "~/Downloads".
        modified_within_days: Optional: only files changed in the last N days.
        limit: How many results to return (default 8).
    """
    limit = max(1, min(int(limit or 8), 25))
    hits = _index_search(query, kind, folder, modified_within_days, limit)
    source = "windows search index"
    if hits is None:
        hits, source = _walk_search(query, folder, modified_within_days, limit), "folder scan"
    return {"files": hits, "count": len(hits), "searched_with": source}


@skill(risk="change")
def open_file(path: str) -> dict:
    """Open a file or folder in its usual app (from a path returned by search_files).

    Args:
        path: Full path of the file or folder.
    """
    p = Path(path).expanduser()
    if not p.exists():
        return {"error": f"{path} doesn't exist. Search for it first."}
    os.startfile(str(p))
    return {"opened": str(p), "message": f"Opening {p.name}."}


def _xml_text(data: bytes) -> str:
    text = re.sub(rb"</w:p>|</a:p>|<w:br/>|</row>", b"\n", data)
    text = re.sub(rb"<[^>]+>", b" ", text)
    return re.sub(r"[ \t]+", " ", text.decode("utf-8", "ignore"))


def extract_text(path: str, max_chars: int = 400_000) -> str:
    """Text of a document, without opening it in an app."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext in TEXT_EXT or (p.stat().st_size < 200_000 and ext == ""):
        return p.read_text(encoding="utf-8", errors="ignore")[:max_chars]
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(p))
        parts, total = [], 0
        for page in reader.pages[:200]:
            t = page.extract_text() or ""
            parts.append(t)
            total += len(t)
            if total > max_chars:
                break
        return "\n".join(parts)[:max_chars]
    if ext in (".docx", ".pptx", ".xlsx"):
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
            if ext == ".docx":
                parts = [z.read("word/document.xml")]
            elif ext == ".pptx":
                slides = sorted((n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))
                parts = [z.read(n) for n in slides]
            else:
                parts = [z.read(n) for n in names if n == "xl/sharedStrings.xml" or n.startswith("xl/worksheets/sheet")]
            return "\n".join(_xml_text(b) for b in parts)[:max_chars]
    raise ValueError(f"Can't read {ext or 'this kind of'} files yet.")


@skill(risk="read")
def read_file(path: str, question: str = "") -> dict:
    """Read a document's text without opening it: txt, md, pdf, docx, pptx, xlsx, csv, code.
    With a question, returns only the passages that answer it.

    Args:
        path: Full path of the file.
        question: Optional: what you want to know from the file.
    """
    p = Path(path).expanduser()
    if not p.is_file():
        return {"error": f"{path} isn't a file. Search for it first."}
    try:
        text = extract_text(str(p))
    except Exception as e:
        return {"error": str(e)}
    if not text.strip():
        return {"error": "The file has no readable text (it may be scanned images)."}
    if question or len(text) > 6000:
        return {"path": str(p), "passages": best_chunks(text, question or p.stem, k=4), "total_chars": len(text)}
    return {"path": str(p), "text": text}


@skill(risk="read")
def ask_my_files(question: str, search_words: str = "", folder: str = "") -> dict:
    """Answer a question from the user's own documents: finds the likely files, reads them
    without opening them, and returns the passages that answer it, with their sources.

    Args:
        question: The question to answer.
        search_words: Optional words to find the right files (defaults to words from the question).
        folder: Optional folder to look in.
    """
    words = search_words or " ".join(w for w in re.findall(r"[A-Za-z0-9][\w\-]{2,}", question)
                                     if w.lower() not in _STOP)[:80]
    hits = _index_search(words, "document", folder, 0, 12) or []
    if not hits and len(words.split()) > 1:
        # Fewer words, wider net.
        for w in sorted(words.split(), key=len, reverse=True)[:3]:
            hits += _index_search(w, "document", folder, 0, 5) or []
    passages = []
    for h in hits[:8]:
        try:
            text = extract_text(h["path"], 200_000)
        except Exception:
            continue
        for c in best_chunks(text, question, k=2):
            passages.append({"source": h["path"], "text": c["text"], "score": c["score"]})
    passages.sort(key=lambda c: c["score"], reverse=True)
    return {"passages": passages[:6], "files_searched": [h["path"] for h in hits[:8]]}


_STOP = set("the a an and or of to in on for with my me i is are was what which who where when how do does did "
            "about from this that file files document documents find tell show please can you".split())
