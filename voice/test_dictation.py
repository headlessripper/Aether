"""Dictation rules: python -m pytest test_dictation.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dictation import Dictation  # noqa: E402


def type_all(d, *said):
    for s in said:
        e = d.command(s)
        if e:
            d_apply(d, e)
        else:
            d.typed(d.format(s))
    return d.buffer


def d_apply(d, e):
    pass  # the buffer already reflects the edit; keystrokes are checked separately


def test_joins_utterances_like_typing():
    d = Dictation()
    assert type_all(d, "Dear Sam,", "Thanks for the invoice.", "We'll pay it on Friday.") == \
        "Dear Sam, thanks for the invoice. We'll pay it on Friday."


def test_keeps_names_and_I_capitalised_mid_sentence():
    d = Dictation()
    assert type_all(d, "I spoke to", "Priya and", "I think it's fine.") == "I spoke to Priya and I think it's fine."


def test_spoken_punctuation():
    d = Dictation()
    assert type_all(d, "hello comma how are you question mark") == "Hello, how are you?"
    d = Dictation()
    assert type_all(d, "First line new line second line period") == "First line\nSecond line."
    d = Dictation()
    assert type_all(d, "Agenda colon budget semicolon hiring", "new paragraph", "thanks") == "Agenda: budget; hiring\n\nThanks"


def test_clean_drops_fillers_and_stutters_faithful_keeps_them():
    assert type_all(Dictation(style="clean"), "Um, I think the the plan works, uh, mostly.") == "I think the plan works, mostly."
    assert type_all(Dictation(style="faithful"), "Um, I think the the plan works.") == "Um, I think the the plan works."


def test_undo_restores_exactly():
    d = Dictation()
    type_all(d, "One sentence.", "Two sentence.")
    e = d.command("scratch that")
    assert e.back == len(" Two sentence.") and e.text == ""
    assert d.buffer == "One sentence."


def test_delete_last_words_and_sentence():
    d = Dictation()
    type_all(d, "Meet me at the station at noon.")
    e = d.command("delete the last two words")
    assert d.buffer == "Meet me at the station" and e.back == len(" at noon.")
    d = Dictation()
    type_all(d, "First one. Second one here.")
    d.command("delete the last sentence")
    assert d.buffer == "First one."


def test_replace_keystrokes_and_learning():
    d = Dictation()
    type_all(d, "Please call Pria at five.")
    e = d.command("replace Pria with Priya")
    assert d.buffer == "Please call Priya at five."
    assert e.back == len("Pria at five.") - len("Pri") and e.text == "ya at five."
    assert e.learn == ("Pria", "Priya")
    undo = d.command("undo")
    assert d.buffer == "Please call Pria at five." and undo.text.endswith("a at five.")


def test_replace_ordinary_word_is_not_learned():
    d = Dictation()
    type_all(d, "The meeting is on Tuesday.")
    e = d.command("change Tuesday to Wednesday")
    assert d.buffer == "The meeting is on Wednesday." and e.learn is not None  # a capitalised name/day is remembered
    d = Dictation()
    type_all(d, "the cat sat")
    assert d.command("replace cat with dog").learn is None


def test_replace_text_that_isnt_there():
    d = Dictation()
    type_all(d, "Hello there.")
    e = d.command("replace banana with apple")
    assert d.buffer == "Hello there." and e.back == 0 and "didn't type" in e.say


def test_capitalize_and_polish_command():
    d = Dictation()
    type_all(d, "we use openvox")
    d.command("all caps that")
    assert d.buffer.endswith("OPENVOX")
    assert d.command("make that more formal").polish == "formal"
    assert d.command("polish that").polish == "polished"


def test_ordinary_sentences_are_not_commands():
    d = Dictation()
    for s in ["I'll replace the battery tomorrow.", "Delete the files we don't need.", "Can you change the plan?"]:
        assert d.command(s) is None


def test_revise_swaps_in_better_transcript_only_at_the_end():
    d = Dictation()
    type_all(d, "Connect the module.")
    start = len(d.buffer)
    out = d.format("Print it to the cereal port.")
    d.typed(out)
    e = d.revise(start, out, "Print it to the serial port.")
    assert d.buffer == "Connect the module. Print it to the serial port."
    assert e.back == len("cereal port.") and e.text == "serial port."
    d.command("undo")
    assert d.buffer == "Connect the module."
    d2 = Dictation()
    type_all(d2, "One.")
    old = d2.format("Two.")
    d2.typed(old)
    type_all(d2, "Three.")
    assert d2.revise(4, old, "Too.") is None  # newer text after it: leave it
