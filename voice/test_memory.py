"""Long-term memory: python -m pytest test_memory.py"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import memory  # noqa: E402


def mem():
    return memory.LongTermMemory(Path(tempfile.mkdtemp()) / "m.db", memory.HashingEmbedder())


def test_explicit_notes_and_recall():
    m = mem()
    m.add("The wifi password for the cabin is on the fridge", "note")
    m.add("My dentist appointment is on the 14th", "note")
    hits = m.recall("where is the cabin wifi password?")
    assert hits and "fridge" in hits[0].text
    assert m.recall("what's the capital of France?") == []   # nothing relevant: nothing injected


def test_observe_keeps_facts_about_you_not_questions():
    m = mem()
    noted = m.observe("My sister is called Priya. What's the weather tomorrow?", "Sunny, 18 degrees.")
    assert noted == ["My sister is called Priya."] or any("sister" in n for n in noted)
    kinds = sorted(x["kind"] for x in m.all())
    assert kinds == ["about_you", "conversation"]
    assert m.observe("Is my name in your memory?", "") == []
    assert any("Priya" in h.text for h in m.recall("what's my sister's name"))


def test_duplicates_reinforce_and_recall_strengthens():
    m = mem()
    a = m.add("I prefer dark mode in every app", "about_you")
    b = m.add("i prefer dark mode in every app", "about_you")
    assert a == b and len(m.all()) == 1
    s0 = m.db.execute("SELECT strength FROM memories").fetchone()[0]
    m.recall("dark mode preference")
    assert m.db.execute("SELECT strength, recall_count FROM memories").fetchone() == (s0 + 0.5, 1)


def test_recency_breaks_ties_and_pruning_spares_notes():
    m = mem()
    old = m.add("Asked: printer is offline | Answered: restart the spooler", "conversation")
    new = m.add("Asked: printer is offline again | Answered: reinstall the driver", "conversation")
    note = m.add("The printer is the HP in the hallway", "note")
    month = time.time() - 30 * 86400
    m.db.execute("UPDATE memories SET last_accessed=?, created=? WHERE id IN (?,?)", (month, month, old, note))
    m.db.commit()
    ids = [h.id for h in m.recall("printer offline", reinforce=False)]
    assert ids.index(new) < ids.index(old)
    assert m.prune() == 1
    left = {x["id"] for x in m.all()}
    assert left == {new, note}


def test_forget_matching_and_association():
    m = mem()
    m.add("My sister lives in Leeds", "about_you")
    m.add("Remember to water the basil", "note")
    assert m.forget_matching("forget where my sister lives") == ["My sister lives in Leeds"]
    assert [x["text"] for x in m.all()] == ["Remember to water the basil"]


def test_remember_pattern():
    assert memory.REMEMBER.match("remember that the gate code is 4471").group("what") == "the gate code is 4471"
    assert memory.REMEMBER.match("Please remember: I take the 8:10 train").group("what") == "I take the 8:10 train"
    assert memory.REMEMBER.match("do you remember my name?") is None


def test_second_person():
    assert memory.to_second_person("My sister Priya lives in Leeds and I'm her brother") == "Your sister Priya lives in Leeds and you are her brother"
    assert memory.to_second_person("I prefer tea, call me Nate") == "You prefer tea, call you Nate"
