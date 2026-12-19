"""Unit tests for the worker's text chunking: python -m pytest voice  (or run this file)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from aether_voice import chunks_for_speech  # noqa: E402


def test_first_chunk_is_short():
    text = ("Aether reads anything on your screen, in any app, using the text the app exposes "
            "or OCR when it does not. Second sentence here.")
    chunks = chunks_for_speech(text)
    assert len(chunks[0]) <= 40
    assert len(chunks[1]) <= 120
    assert " ".join(chunks).replace("  ", " ") .startswith("Aether reads anything")
    assert chunks[-1] == "Second sentence here."


def test_long_sentences_are_split_softly():
    text = "word " * 200
    chunks = chunks_for_speech(text.strip())
    assert all(len(c) <= 280 for c in chunks)
    assert sum(len(c.split()) for c in chunks) == 200


def test_newlines_break_chunks():
    assert chunks_for_speech("Title\nBody text.") == ["Title", "Body text."]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
