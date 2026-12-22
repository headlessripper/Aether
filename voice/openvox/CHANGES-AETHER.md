# Aether's changes to OpenVox

Upstream: 90dcc50 (2.1.0). Push these back with `python tools/sync_openvox.py push` when they're
worth having in OpenVox itself.

- `audio/duplex/aec.py`: `WebRTCEchoCanceller.configure(noise_suppression=, auto_gain_control=)`
  switches processing while running (it rebuilds the processor).
- `audio/duplex/coordinator.py`: `DuplexCoordinator.configure(**opts)` passes that through and
  restarts the warm-up guard, since the echo path is learned again.
- `stt/audio/vad.py`: `SileroVAD.threshold` can be read and changed while running.

- `tts/custom_voices.py` (new), `tts/models.py`, `tts/kokoro_backend.py`: custom Kokoro voices, named
  `custom:<id>`, stored as a style array beside a small JSON file; accepted wherever a voice name is.
  Made by Aether's voice maker (`voice/voice_maker.py`).

- `tts/pocket_backend.py` (new), `tts/models.py`, `tts/voices.py`, `tts/engine.py`,
  `tts/kokoro_backend.py`: Kyutai Pocket TTS as a second engine. Voices `pocket:<preset>` (e.g.
  `pocket:alba`) and `pocket:<id>` (cloned, `pocket-<id>.safetensors` + `.json` in the custom-voices
  folder) validate, resolve and synthesize like any other name; `KokoroBackend.get_voices()` lists
  them when Pocket is installed. Pocket needs torch, so it runs in its own venv as a JSON-lines worker
  (Aether's `voice/pocket_worker.py`; paths overridable with `OPENVOX_POCKET_PYTHON` /
  `OPENVOX_POCKET_WORKER`). `voice_language()` now returns `en-us` for prefixed (`custom:`/`pocket:`)
  names instead of guessing from the first letter (`pocket:` read as Portuguese, which skipped text
  normalization). Kokoro stays the default.

All are additive: existing callers behave exactly as before. Used by Aether's room-adaptive
processing (`voice/acoustics.py`).
