"""Voice mode telling Aether's own voice from yours (no audio devices, no sound)."""
import collections
import time

import numpy as np

import voice_session as vs


def session():
    s = vs.VoiceSession.__new__(vs.VoiceSession)
    s.echo_floor = 0.002
    s.talk_levels = collections.deque(maxlen=int(2.0 * vs.RATE / vs.BLOCK))
    s.said = collections.deque(maxlen=8)
    return s


def test_echo_leak_is_not_an_interruption():
    s, rng = session(), np.random.default_rng(1)
    # Aether talking: what leaks through varies like speech, 0.005-0.03 (it is speech, so VAD says yes).
    leak = [float(x) for x in np.clip(rng.lognormal(np.log(0.012), 0.5, 200), 0.003, 0.03)]
    over = [s._over_echo(l) for l in leak]
    assert sum(over[50:]) <= 2, "Aether's own echo counted as someone talking over it"
    # You speak over it, clearly louder: counts within BARGE_S.
    you = [s._over_echo(0.09) for _ in range(int(vs.BARGE_S * vs.RATE / vs.BLOCK))]
    assert all(you)


def test_first_moment_needs_clear_speech():
    s = session()
    assert not s._over_echo(0.03)   # nothing learned yet: an ordinary leak level doesn't interrupt
    assert s._over_echo(0.08)


def test_own_words_are_recognised():
    s = session()
    s.said.append((time.monotonic(), "The weather in Leeds today is mild with light rain in the afternoon."))
    assert s._echo_of_self("light rain in the afternoon")
    assert not s._echo_of_self("what about tomorrow in London")
    assert not s._echo_of_self("stop")           # short commands always go through
    s.said.clear()
    s.said.append((time.monotonic() - 30, "light rain in the afternoon"))
    assert not s._echo_of_self("light rain in the afternoon")   # long ago: you may be quoting it
