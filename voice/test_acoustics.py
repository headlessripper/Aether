"""Room-adaptive processing rules: python -m pytest test_acoustics.py"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from acoustics import RoomMonitor  # noqa: E402

SR, F = 16000, 320
rng = np.random.default_rng(1)


def frames(noise_db, voice_db=None, speech_every=3, seconds=4.0, clip=False, echo_db=None):
    """(raw, clean, speech, far) frames: background noise, with speech every few frames."""
    out = []
    for i in range(int(seconds * SR / F)):
        n = rng.standard_normal(F).astype(np.float32) * 10 ** (noise_db / 20)
        speaking = voice_db is not None and i % speech_every == 0
        if speaking:
            n = n + np.sin(np.arange(F) * 0.2).astype(np.float32) * 10 ** (voice_db / 20) * 1.414
        if clip and speaking:
            n = np.clip(n * 50, -1, 1)
        far = echo_db is not None and i % speech_every == 1
        clean = rng.standard_normal(F).astype(np.float32) * 10 ** (echo_db / 20) if far else n
        out.append((n, clean, speaking, far))
    return out


def run(mon, fs, windows=2):
    changed = None
    for _ in range(windows):
        for f in fs:
            p = mon.update(*f)
            if p is not None:
                changed = p
    return changed


def test_quiet_room_turns_noise_suppression_off_after_two_windows():
    m = RoomMonitor(SR)
    assert run(m, frames(-70, -25), windows=1) is None   # one window isn't enough
    p = run(m, frames(-70, -25), windows=1)
    assert p is not None and not p.noise_suppression and not p.auto_gain and p.vad_threshold == 0.5


def test_noisy_room_keeps_suppression_and_stricter_detection():
    m = RoomMonitor(SR)
    m.profile.noise_suppression = False
    p = run(m, frames(-40, -20))
    assert p.noise_suppression and p.vad_threshold == 0.65


def test_quiet_voice_turns_gain_on_and_warns_when_very_quiet():
    m = RoomMonitor(SR)
    m.profile.auto_gain = False
    run(m, frames(-75, -52))
    assert m.profile.auto_gain
    assert any("quiet" in w for w in m.profile.warnings)


def test_clipping_and_echo_warnings():
    m = RoomMonitor(SR)
    run(m, frames(-65, -20, clip=True, echo_db=-30))
    w = " ".join(m.profile.warnings)
    assert "clipping" in w and "its own voice" in w
