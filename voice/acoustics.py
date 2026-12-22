"""Acoustic intelligence: measure the room and the microphone, and use the lightest processing that works.

The WebRTC front end has switches, not dials: noise suppression, automatic gain and a high-pass
filter. Each costs something: noise suppression smears consonants and makes recognition slightly
worse in a quiet room, and gain control pumps the background up between words. So they're on only
when the measurements say they help:

  noise suppression  on when the room is noisy (noise floor above -52 dBFS, or speech under 20 dB
                     above it), off in a quiet room (below -58 dBFS and 28 dB of headroom)
  gain control       on when your voice arrives quiet (below -38 dBFS), off when it's healthy
  speech detection   stricter in noise (fewer false starts), more sensitive in quiet
  warnings           clipping (the mic gain is too high; processing can't undo it), very quiet voice,
                     echo left over while Aether talks (speakers loud or close to the mic)

Decisions are made every few seconds from what was measured since the last one, and only change
after two windows agree, so the processing doesn't flip back and forth. Pure numpy; voice_session
feeds it frames and applies the profile (test_acoustics.py covers the rules).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

WINDOW_S = 4.0


def dbfs(rms: float) -> float:
    return 20.0 * np.log10(max(rms, 1e-7))


@dataclass
class Profile:
    noise_suppression: bool = True
    auto_gain: bool = True
    vad_threshold: float = 0.55
    warnings: list[str] = field(default_factory=list)
    reason: str = "measuring the room"

    def key(self) -> tuple:
        return (self.noise_suppression, self.auto_gain, round(self.vad_threshold, 2))


class RoomMonitor:
    def __init__(self, sample_rate: int = 16000):
        self.sr = sample_rate
        self.profile = Profile()
        self._candidate: Profile | None = None
        self._reset_window()
        self.report: dict = {}

    def _reset_window(self) -> None:
        self.noise: list[float] = []    # raw rms of quiet frames (no speech, Aether silent)
        self.speech: list[float] = []   # raw rms of speech frames
        self.echo: list[float] = []     # cleaned rms while Aether talks and you don't
        self.clipped = 0
        self.samples = 0
        self.elapsed = 0.0

    def update(self, raw: np.ndarray, clean: np.ndarray, speech: bool, far_active: bool) -> Profile | None:
        """Feed one frame. Returns a new Profile when the processing should change, else None."""
        if len(raw) == 0:
            return None
        r = float(np.sqrt(np.mean(raw * raw)))
        self.clipped += int(np.sum(np.abs(raw) > 0.985))
        self.samples += len(raw)
        if far_active and not speech:
            self.echo.append(float(np.sqrt(np.mean(clean * clean))) if len(clean) else 0.0)
        elif speech:
            self.speech.append(r)
        else:
            self.noise.append(r)
        self.elapsed += len(raw) / self.sr
        if self.elapsed < WINDOW_S:
            return None
        decided = self.decide()
        self._reset_window()
        if decided.key() == self.profile.key():
            self._candidate = None
            self.profile.warnings, self.profile.reason = decided.warnings, decided.reason
            return None
        if self._candidate is not None and self._candidate.key() == decided.key():
            self.profile, self._candidate = decided, None   # two windows agree: switch
            return decided
        self._candidate = decided
        return None

    def decide(self) -> Profile:
        """What this window's measurements call for."""
        p = Profile(noise_suppression=self.profile.noise_suppression, auto_gain=self.profile.auto_gain,
                    vad_threshold=self.profile.vad_threshold)
        reasons = []
        noise = float(dbfs(float(np.percentile(self.noise, 30)))) if len(self.noise) >= 20 else None
        voice = float(dbfs(float(np.percentile(self.speech, 70)))) if len(self.speech) >= 20 else None
        snr = (voice - noise) if (voice is not None and noise is not None) else None

        if noise is not None:
            if noise > -52 or (snr is not None and snr < 20):
                p.noise_suppression, p.vad_threshold = True, 0.65 if noise > -45 else 0.6
                reasons.append(f"noisy room ({noise:.0f} dBFS)")
            elif noise < -58 and (snr is None or snr > 28):
                p.noise_suppression, p.vad_threshold = False, 0.5
                reasons.append(f"quiet room ({noise:.0f} dBFS)")
        if voice is not None:
            if voice < -38:
                p.auto_gain = True
                reasons.append(f"quiet voice ({voice:.0f} dBFS)")
            elif voice > -32:
                p.auto_gain = False
                reasons.append(f"voice level good ({voice:.0f} dBFS)")
            if voice < -48:
                p.warnings.append("Your voice is very quiet: move closer to the microphone or turn its level up in Windows.")
        clip = self.clipped / max(1, self.samples)
        if clip > 0.001:
            p.warnings.append("The microphone is clipping (too loud): turn its level down in Windows sound settings.")
        if self.echo and noise is not None:
            residual = dbfs(float(np.percentile(self.echo, 80)))
            if residual > noise + 15:
                p.warnings.append("Aether hears its own voice: lower the speaker volume or use headphones.")
        self.report = {"noise_dbfs": None if noise is None else round(noise, 1),
                       "voice_dbfs": None if voice is None else round(voice, 1),
                       "snr_db": None if snr is None else round(snr, 1),
                       "clipping": round(clip * 100, 3),
                       "noise_suppression": p.noise_suppression, "auto_gain": p.auto_gain,
                       "vad_threshold": p.vad_threshold}
        p.reason = ", ".join(reasons) or self.profile.reason
        return p
