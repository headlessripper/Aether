"""Unit tests for the worker's text chunking: python -m pytest voice  (or run this file)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from aether_voice import chunks_for_speech  # noqa: E402


def test_first_chunk_is_short():
    text = ("Aether reads anything on your screen, in any app, using the text the app exposes "
            "or OCR when it does not. Second sentence here.")
    chunks = chunks_for_speech(text)
    assert len(chunks[0]) <= 70 and chunks[0].endswith(",")  # short, and cut where a speaker pauses anyway
    assert len(chunks[1]) <= 210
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


def test_screen_wrapped_lines_are_spoken_as_one_sentence():
    wrapped = "Hello there. The quick brown fox jumps over the lazy\ndog while the farmer watches from the\nporch, drinking his coffee."
    assert any("lazy dog while the farmer watches from the porch" in c for c in chunks_for_speech(wrapped))


def test_headings_list_items_and_hyphenation():
    text = "Settings\nVoice and speed\n- Turn on the GPU voice\n- Pick a hotkey\nIt can be inter-\nrupted at any time by talking."
    assert chunks_for_speech(text) == ["Settings", "Voice and speed", "- Turn on the GPU voice",
                                       "- Pick a hotkey", "It can be interrupted at any time by talking."]
