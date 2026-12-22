"""Dictation: turning what you say into well-formed text in another app, and editing it by voice.

Pure logic, no audio or keyboard: voice_session.py feeds it what was heard and carries out the
keystrokes it returns, so every rule here is unit-tested (test_dictation.py).

What it does
  * Joins utterances the way a person would type them: a space between them, a capital only where a
    sentence starts ("...and then" + "We left" -> "...and then we left"), nothing doubled.
  * Spoken punctuation: "comma", "period" / "full stop", "question mark", "exclamation mark",
    "colon", "semicolon", "new line", "new paragraph".
  * Styles: "faithful" types exactly what was heard (and the vocabulary's name fixes); "clean" also
    drops fillers ("um", "uh", "er") and stutters ("the the"). Neither changes a word you meant.
    Rewording only happens when you ask ("polish that"), and "undo" brings the original back.
  * Edits by voice, only on text Aether typed in this field: "delete that" / "undo", "delete the
    last word" / "last 3 words", "delete the last sentence", "replace X with Y", "capitalize that",
    "polish that" (and "make that more formal/shorter/friendlier").
  * Learns: "replace Pria with Priya" adds Priya to your words and fixes "Pria" from then on.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---- spoken punctuation
PUNCT = [
    (r"\bnew paragraph\b", "\n\n"),
    (r"\b(?:new line|next line)\b", "\n"),
    (r"\bquestion mark\b", "?"),
    (r"\b(?:exclamation mark|exclamation point)\b", "!"),
    (r"\b(?:full stop|period)\b(?=\s*(?:$|\n|new line|new paragraph))", "."),
    (r"\bsemicolon\b", ";"),
    (r"\bcolon\b(?=\s*(?:$|\n|[a-z]))", ":"),
    (r"\bcomma\b", ","),
]
FILLERS = re.compile(r"(?<![\w'])(?:u+m+|u+h+|e+r+m*|a+h+|hmm+|mm+)(?![\w'])[,.]?\s*", re.I)
STUTTER = re.compile(r"\b(\w+)(?:[,\s]+\1\b)+", re.I)
ENDS_SENTENCE = re.compile(r"(?:[.!?…][\"')\]]*|\n)\s*$")

# ---- edit commands (the whole utterance is the command)
UNDO = re.compile(r"^\W*(?:delete that|scratch that|undo(?: that)?|remove that|take that back)\W*$", re.I)
DEL_WORDS = re.compile(r"^\W*(?:delete|remove) (?:the )?last (?:(\w+) )?words?\W*$", re.I)
DEL_SENTENCE = re.compile(r"^\W*(?:delete|remove) (?:the )?last sentence\W*$", re.I)
REPLACE = re.compile(r"^\W*(?:replace|change) [\"“']?(.+?)[\"”']? (?:with|to|into) [\"“']?(.+?)[\"”']?\W*$", re.I)
CAPITALIZE = re.compile(r"^\W*(?:capitali[sz]e|cap) (?:that|the last word)\W*$", re.I)
ALL_CAPS = re.compile(r"^\W*(?:all caps|uppercase) (?:that|the last word)\W*$", re.I)
POLISH = re.compile(r"^\W*(?:polish that|clean (?:that|it) up|fix (?:the )?grammar|make (?:that|it) (?:more )?(\w+(?: \w+)?))\W*$", re.I)
NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
           "a": 1, "an": 1}


@dataclass
class Edit:
    """Keystrokes to carry out: press Backspace `back` times, then type `text`."""
    back: int = 0
    text: str = ""
    say: str = ""            # what to show the user ("Replaced 3 words")
    learn: tuple[str, str] | None = None   # (heard, meant) to add to the vocabulary
    polish: str = ""         # non-empty: ask the language model to reword the last part this way


@dataclass
class Dictation:
    style: str = "clean"     # "faithful" | "clean"
    buffer: str = ""         # what Aether typed into this field, in order (it can only edit this)
    chunks: list[tuple[int, str]] = field(default_factory=list)  # (start in buffer, text before an edit) for undo

    def reset(self) -> None:
        self.buffer = ""
        self.chunks = []

    # ---- dictated text
    def format(self, heard: str) -> str:
        """The text to type for `heard`, given what's already in the field."""
        t = heard.strip()
        if self.style == "clean":
            t = FILLERS.sub("", t)
            t = STUTTER.sub(r"\1", t)
        for pat, mark in PUNCT:
            t = re.sub(r"[,.]?\s*" + pat + r"[,.]?", mark, t, flags=re.I)
        t = re.sub(r"[ \t]+([,.;:?!])", r"\1", t)           # no space before punctuation
        t = re.sub(r"([,.;:?!])(?=[A-Za-z])", r"\1 ", t)     # one after it
        t = re.sub(r"[ \t]*\n[ \t]*", "\n", t)
        t = re.sub(r"([.?!])\n", r"\1\n", t)
        t = re.sub(r"\n(\w)", lambda m: "\n" + m.group(1).upper(), t)
        t = re.sub(r"[ \t]{2,}", " ", t).strip(" ")
        if not t:
            return ""
        prev = self.buffer
        if prev and not ENDS_SENTENCE.search(prev) and t[0].isupper() and _ordinary_start(t):
            t = t[0].lower() + t[1:]                         # carrying on a sentence
        if (not prev or ENDS_SENTENCE.search(prev)) and t[0].islower():
            t = t[0].upper() + t[1:]                         # starting one
        if prev and not prev[-1].isspace() and t[0] not in ",.;:?!\n":
            t = " " + t
        return t

    def typed(self, text: str) -> None:
        """Record that `text` was typed at the end of the field."""
        self.chunks.append((len(self.buffer), ""))
        self.buffer += text

    # ---- commands
    def command(self, heard: str) -> Edit | None:
        """An edit if `heard` is an editing command, else None (it's text to type)."""
        h = heard.strip()
        if UNDO.match(h):
            return self._undo()
        if (m := DEL_WORDS.match(h)):
            n = NUMBERS.get((m.group(1) or "one").lower()) or (int(m.group(1)) if (m.group(1) or "").isdigit() else 1)
            return self._delete_words(n)
        if DEL_SENTENCE.match(h):
            return self._delete_sentence()
        if (m := REPLACE.match(h)) and self.buffer:
            return self._replace(m.group(1), m.group(2))
        if CAPITALIZE.match(h) or ALL_CAPS.match(h):
            return self._case(upper=bool(ALL_CAPS.match(h)))
        if (m := POLISH.match(h)) and self.buffer:
            how = (m.group(1) or "").lower() or "polished"
            return Edit(polish=how, say=f"Rewording that ({how})…")
        return None

    def _tail_edit(self, start: int, new_tail: str, say: str, learn=None) -> Edit:
        """Rewrite the buffer from `start`: Backspace over the old tail, type the new one."""
        start = max(0, min(start, len(self.buffer)))
        old_tail = self.buffer[start:]
        common = 0                                            # keep what doesn't change
        while common < min(len(old_tail), len(new_tail)) and old_tail[common] == new_tail[common]:
            common += 1
        edit = Edit(back=len(old_tail) - common, text=new_tail[common:], say=say, learn=learn)
        self.chunks.append((start, old_tail))
        self.buffer = self.buffer[:start] + new_tail
        return edit

    def _undo(self) -> Edit:
        if not self.chunks:
            return Edit(say="Nothing to undo.")
        start, before = self.chunks.pop()
        tail = self.buffer[start:]
        common = 0
        while common < min(len(tail), len(before)) and tail[common] == before[common]:
            common += 1
        self.buffer = self.buffer[:start] + before
        return Edit(back=len(tail) - common, text=before[common:], say="Undone.")

    def _delete_words(self, n: int) -> Edit:
        m = re.search(r"(?:\s*\S+){%d}\s*$" % max(1, n), self.buffer)
        start = m.start() if m else 0
        return self._tail_edit(start, "", f"Deleted {n} word{'s' if n != 1 else ''}.")

    def _delete_sentence(self) -> Edit:
        body = self.buffer.rstrip()
        m = None
        for m in re.finditer(r"[.!?…][\"')\]]*\s+|\n", body):
            pass
        cut = m.end() if m and m.end() < len(body) else 0
        start = cut
        while start > 0 and self.buffer[start - 1] == " ":
            start -= 1                                        # also the space before it
        return self._tail_edit(start if cut else 0, "", "Deleted the last sentence.")

    def _replace(self, old: str, new: str) -> Edit:
        old, new = old.strip(), new.strip()
        hits = list(re.finditer(rf"(?<![\w']){re.escape(old)}(?![\w'])", self.buffer, re.I))
        if not hits:
            return Edit(say=f"I didn't type “{old}” here.")
        h = hits[-1]
        found = h.group(0)
        if found[:1].isupper() and new[:1].islower():
            new = new[0].upper() + new[1:]
        tail = new + self.buffer[h.end():]
        learn = (found, new) if _looks_like_a_name(new) else None
        return self._tail_edit(h.start(), tail, f"Replaced “{found}” with “{new}”.", learn=learn)

    def _case(self, upper: bool) -> Edit:
        m = re.search(r"(\S+)(\s*)$", self.buffer)
        if not m:
            return Edit(say="Nothing to change.")
        word = m.group(1)
        new = word.upper() if upper else word[:1].upper() + word[1:]
        return self._tail_edit(m.start(), new + m.group(2), "Done.")

    def revise(self, start: int, old: str, better_heard: str) -> Edit | None:
        """A more accurate transcription arrived for the piece typed at `start` (`old`): the edit that
        swaps it in, or None when it's the same, or it's no longer the last thing typed (never reach
        back past newer text). The undo history keeps one entry for the piece, so "undo" removes it."""
        if len(self.buffer) - len(old) != start or not self.buffer.endswith(old):
            return None
        saved, self.buffer = self.buffer, self.buffer[:start]
        new = self.format(better_heard)
        self.buffer = saved
        if not new.strip() or new == old:
            return None
        common = 0
        while common < min(len(old), len(new)) and old[common] == new[common]:
            common += 1
        self.buffer = self.buffer[:start] + new
        return Edit(back=len(old) - common, text=new[common:], say="Corrected.")

    def last_part(self) -> tuple[int, str]:
        """The last dictated piece (for "polish that"): from the last chunk start."""
        start = next((s for s, before in reversed(self.chunks) if before == ""), 0)
        return start, self.buffer[start:]

    def polished(self, start: int, text: str) -> Edit:
        lead = re.match(r"\s*", self.buffer[start:]).group(0)
        return self._tail_edit(start, lead + text.strip(), "Reworded. Say “undo” for the original.")


def _ordinary_start(t: str) -> bool:
    """Lowercase the first word when carrying on a sentence, unless it's "I" or a name."""
    w = re.match(r"[A-Za-z']+", t)
    if not w:
        return False
    word = w.group(0)
    if word in ("I", "I'm", "I'll", "I've", "I'd") or (len(word) > 1 and word.isupper()):
        return False
    try:
        from spell import known
        return known(word.lower()) and not _is_term(word)
    except Exception:
        return False


def _is_term(word: str) -> bool:
    try:
        import vocab
        return any(t.get("term", "").lower() == word.lower() for t in vocab.TERMS + vocab.user_terms())
    except Exception:
        return False


def _looks_like_a_name(s: str) -> bool:
    """Worth remembering: a capitalised word or one the dictionary doesn't know."""
    words = re.findall(r"[A-Za-z][\w'-]*", s)
    if not words or len(words) > 3:
        return False
    try:
        from spell import known
        return any(w[0].isupper() or not known(w.lower()) for w in words)
    except Exception:
        return any(w[0].isupper() for w in words)
