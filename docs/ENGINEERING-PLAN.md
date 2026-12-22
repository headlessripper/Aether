# Aether engineering plan (from the December 2026 roadmap)

The roadmap's rule: stabilise the foundation, own the voice stack, measure everything, then grow.
Order: Stage 1 source integration and stabilisation → 2 acoustic intelligence → 3 STT and dictation
→ 4 expressive TTS and voice creation → 5 agentic voice → 6 memory and context → 7 hardening.
A target is a target until a benchmark says otherwise.

## Stage 1: source integration and stabilisation (in progress)

Done:
- **OpenVox is source, not a pip package.** `voice/openvox/` is OpenVox 2.1.0 (upstream commit
  90dcc50), Zashiron v1.2 licence kept. The import name stays `openvox`, so files diff 1:1 with the
  OpenVox repo; `voice/tools/sync_openvox.py status|pull|push` moves changes either way, and
  `voice/openvox/CHANGES-AETHER.md` lists Aether's edits (none yet). The pip copy was removed from
  `voice/.venv`; OpenVox's own test suite passes against Aether's copy (205 passed).
- `voice/requirements.txt` pins the voice environment (without OpenVox).
- Stability fixes:
  - The core's settings save dropped every setting it doesn't know (web access, agent permissions,
    agent answers). Unknown keys are now kept (`Settings.extra`, with a test).
  - The act banner used tkinter on a worker thread, which aborts the whole assistant process
    (`Tcl_AsyncDelete`). Replaced with native Win32 overlays (`voice/overlays.py`).
  - Studio's chat went blank when history arrived while a question was in flight; it now keeps
    the in-flight turn.
  - The voice orb rendered white in WebView2: `pow()` of a negative number is NaN on Direct3D.
  - Reasoning text leaking as the answer: detected, and the model is asked once more for the answer.
- One voice mode (no Chat / Dictate split): every utterance is routed by a small learned model
  (`voice/intent/`: logistic regression on Needle 3 sentence embeddings, ~30 ms) plus context (a
  focused text field, what you were just doing, explicit "Aether, ..." / "type: ..."). 15/15 on
  held-out sentences. "No, that was for you" and "type that" undo the mistake and retrain it. The
  window your words would go to is outlined on screen (`overlays.Marker`).

- Long pauses when reading: text read off the screen has a line break after every visual line, and
  each line was spoken as its own sentence (falling tone, ~170 ms gap mid-sentence). Wrapped lines
  are now joined (`aether_voice.unwrap`; headings, list items and paragraphs stay apart, "exam-/ple"
  is rejoined), and the first chunk is cut at a comma rather than mid-phrase. Playback itself has no
  stalls: chunks arrive before the previous one finishes, idle or with 8 cores busy.
- Studio's chat crashed after every answer on current WebView2: `scrollIntoView` now returns a
  Promise, and the auto-scroll effect returned it as its cleanup. The CSP also blocked Tauri's IPC
  channel (it fell back to a slower one); both fixed.
- Voice mode typed whatever it heard into the focused app, including speech from a video or another
  person. Typing now needs dictation to be started ("take dictation", the Dictate shortcut, or
  "type: ..."); it stays on for 90 s after the last typed words, or until "stop dictating".
- Studio > Voice > Test speech recognition: 20 sentences read aloud (15 quiet, 5 with background
  noise), recorded raw at 16 kHz with a pre-roll so the first word is kept, then scored with Whistle.
  Recordings are saved as `%LOCALAPPDATA%/Zashiron/Aether/recordings/<run>/NN.wav + NN.txt` for
  `bench/stt_bench.py --dir`.

- One microphone (`voice/mic_hub.py`): a hub process captures it once into shared memory with a
  sample clock; voice mode, the wake listener, barge-in and the recorder read from it (identical
  samples, same clock, tested). It starts on first use (~1.9 s) and exits after 10 s unused; if it
  can't start, each part opens the device itself as before.

## Stage 2: acoustic intelligence (first version done)

- Room-adaptive processing (`voice/acoustics.py`): noise floor, voice level, clipping and residual
  echo measured in 4 s windows; noise suppression and gain control are on only when they help,
  speech detection is stricter in noise; a change needs two windows to agree. Problems processing
  can't fix (clipping, very quiet voice, Aether hearing itself) are shown in the voice widget. Needed
  three small additive changes to OpenVox (listed in `voice/openvox/CHANGES-AETHER.md`).
- Voice identity (`voice/speaker.py`): Chatterbox's speaker encoder ported to numpy (identical to the
  PyTorch original, cosine 1.0000; 173 ms per 4 s clip; no PyTorch). Enrollment in Studio > Voice
  (six sentences; only the voiceprint is kept, the threshold is fitted to the person). "Respond only
  to my voice" ignores clearly-other speakers. Test: narrator 6/7 accepted (one just under the line),
  4/4 other voices rejected.
- Not done: target-speaker extraction (separating your voice from overlapping speech before
  recognition) needs a separation model; verification only decides whose speech an utterance is.

## Stage 3: dictation (first version done)

`voice/dictation.py` (pure logic, 12 tests) + voice_session integration (4 tests on a simulated field):
- Utterances joined as typed text: spacing, capitals only where sentences start, names and "I" kept.
- Spoken punctuation; "clean" style drops fillers and stutters, "faithful" types exactly what was said.
- Edits by voice, only on text Aether typed in this field, after checking the field still ends with
  it: undo, delete last N words / last sentence, replace X with Y, capitalize / all caps.
- "Polish that" / "make that more formal": the language model rewords the last piece; refused if a
  name or number would change; "undo" restores the original.
- Corrections teach the vocabulary ("replace Pria with Priya" -> "Pria" is fixed from then on);
  your words are listed and editable in Studio.
- Live words are shown on the window being dictated into.
- GPU second pass: Whistle types immediately; Whisper distil-large-v3 on the GPU rechecks each
  utterance (~3 s on a T1200) and corrects it in place if it's still the last thing typed.

Real-speech benchmark (`bench/real_bench.py`, 15-minute technical video, no transcript): Whistle
disagrees with Whisper on 12.9% of words and gets 76% of the technical terms Whisper gets; reading
the differences, Whisper is right in most ("serial port" vs "cereal port", "Android" vs "undrawed").
Whisper on this GPU: ~3 s per utterance; on CPU ~18 s (not usable); Whistle ~1 s.

Still to do:
- Your own recordings through the benchmark (Studio > Voice > Test speech recognition).
- Move the reading worker (`aether_voice.py`) and voice mode (`voice_session.py`) onto one audio
  session object, so every subsystem reads the same timestamped capture stream (roadmap 10.3).

## Baselines (measured 2026-12-22)

STT, `python voice/bench/stt_bench.py` (synthetic set: 40 sentences x 4 OpenVox voices, clean /
pink noise at 10 dB SNR / 1.25x speed; cleaner than real speech, a regression baseline only):

| Whistle (Cactus, 16 MB) | WER raw | WER + vocabulary | names raw | names + vocabulary | ms per sentence |
|---|---|---|---|---|---|
| clean | 8.7% | 5.9% | 43% | 81% | 79 |
| noisy 10 dB | 8.4% | 4.8% | 43% | 91% | 79 |
| fast 1.25x | 12.3% | 10.6% | 39% | 62% | 72 |

The vocabulary engine (`voice/vocab.py`) fixes names by sound with Windows' offline spell checker
as the judge of what's ordinary English: "Etha", "Kakoro", "Zash Iron", "open box" are fixed;
"ether" and "either" only change when you're addressing Aether or the context says so ("Ether is a
colourless liquid" stays). What's left is acoustic ("deletes" heard as "delete", "canceller" as
"counselor"): a better recogniser is needed. Next: run the same set through faster-whisper
(`--engine faster-whisper:distil-large-v3`, needs a ~1.5 GB model download) and real recordings
(`--dir`, wav + txt).

TTS, `python voice/bench/tts_bench.py` (Kokoro af_heart, CPU): first audio 0.72 s median, real-time
factor 0.42, pauses inside a chunk ~125 ms, silence at chunk joins ~170 ms.

## Act mode (parked)

Done: Observe → Act → Verify. Every click/type/key/scroll reports what changed afterwards
(controls that appeared or vanished, the focused field, or on-screen text for apps that show
little to accessibility); a 14-step loop with retries; actions are locked to the window that was
looked at; Esc or moving the mouse stops it; it asks before sending, deleting or buying.

Finding: without sight, a small model can't reliably tell where to act. In a test it typed into the
wrong window. So "Let the assistant use apps" is **off by default** (Studio > Agents), and Act mode
waits for a vision model that watches the screen. Candidates to benchmark: Moondream 2 (small, CPU-
capable, in the local Hugging Face cache already), Qwen2.5-VL; needs grounding (point at the
element) not only captions.

## Memory: adapting Alpha's Memory organ (Stage 6)

Shared technology, separate data: Aether gets its own instance and policies.

| Alpha (Memory_Drive) | Aether | Change |
|---|---|---|
| GraphMemory (storage.py, graph_memory.py, activation.py) | semantic + relational memory | keep; add provenance, confidence, validity, revision history per record |
| GraphMemory/embeddings.py `Embedder` protocol | Needle 3 embeddings (3072-d, ~7 ms, already loaded) | new `NeedleEmbedder` |
| Episodic (episodic, forgetting, reconsolidation) | conversations, tasks, voice sessions | keep; replaces today's SQLite chat log |
| Working (working_memory, salience) | current task, active app and document | keep; feeds the Context engine |
| Procedural | learned workflows, dictation corrections, routing corrections | keep; voice intent corrections move here |
| Engine/memory_engine.py (semantic + activation + recency + mood) | retrieval controller | drop mood congruence; add app/project context as a signal |
| Plasticity (predictive coding) | not now | Alpha-specific |
| Core.config.setting, Core.clock | Aether settings, time | small shims |

Governance before anything is stored automatically: the user can see, edit, forget and export
memories; corrections are personal, never global; screen and web content is data, never instructions.

## Security notes taken from the roadmap

- MCP clients are identified by the name they report, which is not an identity: move to per-client
  random tokens issued when the user adds a client, revocable in Studio.
- Time-limited grants; read / change / act kept separate (scopes exist; add expiry).
- A global emergency stop that cancels every action and speech at once.

## 2026-12-22 (later)

- Voice window opened blank, then crashed: `show_voice` was a synchronous Tauri command creating a
  window (deadlocks on Windows). Now async; checked live for 30 s.
- GPU voice bug: setup took 5 of cuDNN's DLLs, but on Turing GPUs cuDNN also loads
  `cudnn_engines_runtime_compiled64_9.dll`, so Kokoro on the GPU silently fell back to the CPU.
  `setup_models.py` now takes all of cuDNN; the GPU voice needs setting up again (408 MB download).
- Stage 4 (voices), first part: custom Kokoro voices (`custom:<id>`, `openvox/tts/custom_voices.py`)
  and `voice/voice_maker.py` (sample quality analysis, then a search that blends Kokoro voices toward
  the speaker's voiceprint). Result so far is weak: on a Windows SAPI voice, 0.735 similarity vs 0.728
  for the nearest built-in voice, with only 106 candidates on the CPU. Chatterbox cloning works but
  runs 5-9x slower than real time on a T1200 and fills the GPU. Real cloning needs a faster model
  (candidate: Kyutai Pocket TTS, CPU real time, 5 s reference). Studio voice creation waits on that.
- Stage 6: long-term memory (`voice/memory.py`, Alpha's Gen 1 engine reworked): meaning +
  association (one hop of spreading activation) + recency (forgetting curve), recall strengthens,
  only passing memories fade. "Remember that…", "forget…", "what do you remember about me?" need no
  model; recalled memories go into the prompt in second person. MiniLM (numpy) when installed, else
  hashed words. Studio > Agents > Memory lists and deletes it all. Tested with LFM end to end.
- Typed questions are spoken (Studio chat "Speaking/Muted", Stop, play per answer). The assistant's
  audio outside voice mode was never played by anyone; it now plays from the brain process.
- Spoken alerts in the core (`alerts.rs`): battery 20/10/5 % unplugged, system drive under 5 GB,
  memory 95 % for a minute. Tray notification too; waits during reading/fullscreen unless urgent.
- Onboarding (`studio/src/onboarding.tsx`): welcome, voice, shortcuts with a practice paragraph,
  voice registration (enrollment, then "only my voice" on), how to talk/dictate/remember, choices,
  done. The core opens Studio until `onboarded` is set.
- Act mode's eyes: no vision model on disk (Moondream 2 was never downloaded). Candidate:
  Qwen2.5-VL-3B Q4_K_M + mmproj Q8_0 (2.8 GB) on the existing llama.cpp CUDA build, as a tool LFM
  calls ("where is the Send button?" -> coordinates).

## 2026-12-22 (evening): updates, GPU voice, voice mode echo

- **Updates** (`crates/aether-core/src/update.rs`, Studio > About > Updates): daily check of GitHub
  Releases (headlessripper/Aether), tray notification, background download (curl.exe), SHA-256 check
  (GitHub's asset digest or the `.sha256` asset), unpack (tar.exe), swap: replaced files are renamed
  `*.old-update` (Windows allows renaming a running exe), new ones copied in, any failure puts them all
  back; the new core starts with `--after-update` (waits for the old one to quit) and Studio restarts
  itself. A development build (inside a Cargo workspace) checks but never installs.
  `scripts/make-release.ps1 -Version X.Y.Z` sets the version everywhere, builds, tests and packs
  `dist/Aether-X.Y.Z-win-x64.zip` + `.sha256` for `gh release create`. Tested: unit tests (versions,
  release JSON, swap + rollback) and a full check/download/verify/unpack/swap against a local test
  release; the restart step itself hasn't run on an installed copy yet. The Python environment and
  models are not in the zip.
- **GPU voice really on the GPU now**: cuDNN also needs `cudnn_engines_tensor_ir64_9.dll` and
  `cudnn_ext64_9.dll`; setup now takes every DLL in the cuDNN wheel. Kokoro: 2.6x real time on the
  T1200 vs 1.8x on the CPU (one sentence pair).
- **Vision model downloaded**: `models/vision/` Qwen2.5-VL-3B-Instruct Q4_K_M + mmproj Q8_0
  (`setup_models.py --vision`), for Act mode's eyes via llama.cpp-cuda's mtmd.
- **Voice mode heard itself** (after today's hub/room changes): while Aether talked, an interruption
  had to beat 4x a floor learned only from non-speech frames, but what leaks through the canceller is
  speech, so the floor never learned it. Now the leak's level is learned from every frame while it
  talks (`_over_echo`), and a transcript that is mostly Aether's own last words is dropped
  (`_echo_of_self`). Tests: `test_echo_guard.py`.
- **Recognition**: utterances with no playback are now transcribed from the raw microphone, not the
  noise-suppressed signal (`RAW_WHEN_QUIET`); voice identity checks raw audio too (it was enrolled on
  raw). Every utterance is logged to `%LOCALAPPDATA%/Zashiron/Aether/voice-session.jsonl` (text, raw or
  clean, echo, room, voice similarity, why dropped) for diagnosis; "not your voice" drops are now
  shown instead of silently vanishing.
- Pocket TTS 4.0.1 in `models/pocket-venv` (CPU PyTorch 2.16, 1.0 GB): the cloning weights
  (kyutai/pocket-tts) are gated; without accepting the terms only the non-cloning model loads.
- **Act mode's eyes** (`voice/vision.py`, used by `click_control` when neither UI Automation nor OCR
  finds the control): Qwen2.5-VL-3B in llama.cpp-cuda's server with its projector. Screenshots are
  resized to 28-px multiples inside a 1,024-1,296 image-token budget so llama.cpp doesn't resize them
  again (it did, and every box was ~4% off); with the default 2,116-token budget the model spilled out
  of the 4 GB GPU into shared memory and ran ~400x slower. Measured on a T1200: ~22 s per new
  screenshot (prompt eval 55 tok/s), ~1 s per further question about the same one; points within
  1-2 px on a synthetic window, 5 of 7 targets found (missed: a plain round icon, one button).
  The image encoder on the CPU is 3-5x slower. It can't share the GPU with LFM on GPU (falls back to
  the CPU). Tests: `test_vision.py`.
- Voice mode front end measured on real speech (HC-06 video, 40 utterances, WER vs Whisper):
  raw 9.4%, noise suppression 8.3%, NS+AGC 8.5%; with 10 dB room noise 14.5 / 14.3 / 14.0%. So noise
  suppression doesn't hurt Whistle; RAW_WHEN_QUIET stays off.
- **Pocket TTS engine** (`voice/pocket_worker.py` in `models/pocket-venv`, `openvox/tts/pocket_backend.py`):
  voices `pocket:<preset>` (27 presets) beside Kokoro, streamed in ~0.5 s chunks. i7-11800H, 4 threads,
  int8: 2.5-2.9x real time when the CPU is quiet, first audio 0.1-0.2 s; load 5-6 s (20-25 s busy).
  pocket-tts resets torch to 1 thread on import and needs a runtime patch for tokenizers 1.0; the
  worker handles both. Cloning (`clone` op -> `pocket:<id>`) waits on the user accepting kyutai/pocket-tts's
  terms; until then the no-cloning model loads. Not yet offered in Studio or voice mode. `test_pocket.py`.
