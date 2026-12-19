# Aether: architecture (draft 1)

Aether is a Windows-native layer that can **read** any part of the screen aloud (OpenVox),
**listen** to the user, and later **act** on Windows for the user or for an external agent.

The design rule behind everything below: **the part that is always running must be tiny and
asleep. Anything heavy starts only when needed and goes away again.**

---

## 1. What changes from the first plan, and why

| First plan | Aether plan | Why it is smarter |
|---|---|---|
| One Tauri + React app, always running | **Three processes**: a tiny resident Rust core, an on-demand voice worker, an on-demand settings app | WebView2 alone costs 100–200 MB of RAM. The resident core can idle at roughly 10–15 MB and 0% CPU. |
| shadcn/ui in an always-running web view | **shadcn/ui in an on-demand Studio** (Tauri 2 + React, over a Windows Mica/acrylic window); everything that must be instant is drawn natively by the core | Keeps the shadcn look the user chose, while the web engine (WebView2) only exists while Studio is open. |
| OCR as the fallback | **Fusion**: UI Automation text and a screen capture start together; a coverage map finds areas the real text misses; only those gaps are OCR'd (Windows OCR or PP-OCRv5, picked by confidence) | Exact text wherever the app exposes it, OCR only where needed, and mixed content (text plus images of text) handled in one pass. See §3. |
| Python handles speech and playback | Python **only synthesises**; the Rust core plays audio through WASAPI | Stop and pause are instant and never depend on a Python process. The worker can be killed or restarted mid-sentence without a click in the audio. |
| GPU/CPU decided by polling hardware | **Decide at the moment of each request**, from cheap signals, and learn from measured latency | Nothing runs between requests. Polling even once a second keeps the process from going to sleep. |
| REST + WebSocket + MCP servers | **One command bus** in the core over a named pipe; MCP is a thin stdio bridge; HTTP is off by default | No open network port by default. The UI, hotkeys and agents all call the same commands, so every feature is agent-ready on day one. |
| Agent features added later | Capability scopes (`speak`, `read.screen`, `act.input`) built into the command bus from the start | The "Act" mode later is a new set of commands, not a redesign. |

---

## 2. Processes

```
┌─────────────────────────── always running (~10–15 MB, 0% CPU idle) ───────────────────────────┐
│ aether-core.exe (Rust, windows-rs)                                                              │
│  tray icon · global hotkeys · capture overlay · UI Automation · Windows OCR · screen capture    │
│  WASAPI playback · resource arbiter · settings store · command bus (named pipe)                 │
└───────────────▲──────────────────────────────▲───────────────────────────────▲──────────────────┘
                │ PCM audio chunks             │ commands/events               │ commands/events
┌───────────────┴──────────────┐  ┌────────────┴──────────────┐  ┌─────────────┴────────────────┐
│ aether-voice (Python+OpenVox)│  │ Aether Studio (Tauri 2,    │  │ aether-mcp.exe (stdio MCP)   │
│ spawned on first use, kept   │  │ React + shadcn/ui, Mica)   │  │ started by Claude, Codex or  │
│ warm N min, then exits       │  │ settings, voices, agents;  │  │ any MCP client; forwards to  │
│ → 0 MB, 0 VRAM when idle     │  │ exits ~60 s after closing  │  │ the pipe with a scoped token │
└──────────────────────────────┘  └───────────────────────────┘  └──────────────────────────────┘
```

### The interface: shadcn/ui on Windows glass

| Surface | Drawn by | Material |
|---|---|---|
| Studio (settings, voices, appearance, agents, performance) | Tauri 2 app (Rust host + WebView2), React, Tailwind, **shadcn/ui** themed with the Aether palette | Window uses Windows 11 **Mica** (acrylic on request) through Tauri window effects; cards are translucent shadcn surfaces with a backdrop blur, solid under long text |
| Tray right-click menu | Win32 menu from the core (Windows 11 draws it in its own style) | system |
| Capture overlay, reading pill, "Acting" banner | Rust core (GDI today; Direct2D later) | the overlay stays clear; pill and banner use the DWM transient (acrylic) backdrop |

Why this split: a web view costs far more memory than the core, so it must not be resident.
Studio starts only when opened and exits when its window closes. The things that must appear
instantly (overlay, menu, pill, banner) are few and simple, so the core draws them itself.
Studio talks to the core over the same named-pipe command bus agents use, and reads and writes
the same `settings.json`.

Glass rules: glass for the window background, never directly under long text; when the user
turns off Windows "Transparency effects", or uses battery saver or high contrast, Studio falls
back to solid colours automatically.

**Why not a Windows service:** services run in session 0 and cannot draw overlays on the user's
desktop. The core is a per-user process started at sign-in (`HKCU\...\Run`, or a `StartupTask`
if packaged as MSIX), single instance via a named mutex.

---

## 3. Read: smart extraction, from a dragged box to speech

The goal is **the exact text the user meant, in reading order, fast**. Instead of a fixed
"try A, then B, then C" chain, Aether treats each source as evidence with a confidence and
coverage, and **fuses** them.

### 3.1 Ways to select (less dragging, more intent)

| Gesture | What Aether reads |
|---|---|
| Hotkey + drag a box | The region, snapped to whole lines (Shift = no snapping) |
| Hotkey + click on a paragraph | That paragraph (UI Automation `RangeFromPoint`, expanded to the paragraph) |
| Hotkey + double-click | From that point to the end of the document or article |
| Hotkey with text already selected | The selected text (read from UI Automation, never by faking Ctrl+C) |
| Hover + hotkey | The element under the cursor: a button label, a tooltip, an image's alt text |

### 3.2 The pipeline

1. **Identify the target (≈1 ms).** Which window, process and monitor the box covers, and what
   kind of surface it is: browser, Office, PDF viewer, terminal, Electron app, game or full-screen
   DirectX, remote desktop or Citrix, protected video. This picks the plan, and per-app memory (§5)
   can skip straight to what worked last time.
2. **Start two things at once.**
   - **Structure track:** UI Automation `TextPattern` ranges inside the box, each with its exact
     bounding rectangles, plus the control type of each element (document text vs. button vs. menu).
   - **Pixel track:** capture the region at native resolution (Windows Graphics Capture,
     per-monitor DPI aware). Capture is cheap; OCR only runs if needed.
3. **Coverage map.** Draw every UI Automation text rectangle onto a mask of the box. If text covers
   the visible text areas, done: it is exact and costs nothing more.
4. **OCR only the gaps.** Areas with visible text but no UI Automation coverage (an image inside a
   web page, a canvas-drawn chart label, a scanned PDF page) are cropped and sent to OCR. Most
   captures never need OCR; mixed ones only OCR the small parts that need it.
5. **OCR engine, picked per job.**
   - **Windows OCR** (`Windows.Media.Ocr`): built in, no model, very fast; good for clean UI text.
   - **PP-OCRv5** on ONNX Runtime (DirectML or CPU): a ~5M-parameter recogniser that holds up on
     small, coloured, low-contrast and multilingual text. Loaded on demand, released after use.
   - Preprocessing for both: upscale small text 2×, invert light-on-dark text, sharpen.
   - Each word comes back with a confidence. Low-confidence lines are re-run with the other engine
     and the better result kept.
6. **Layout and reading order.** Group words into lines and lines into blocks; detect columns
   (XY-cut); keep tables as rows; read captions after their figure. UI Automation control types
   drop UI chrome (buttons, "Reply · Share · 3h") without guesswork.
7. **Clean-up.** Join hyphenated line breaks, fix ligatures, expand symbols and units, read URLs,
   email addresses, code and maths sensibly, fix low-confidence OCR words with a spelling dictionary.
8. **Speak and follow along.** Sentences stream to the voice worker (§4). Text from UI Automation
   gets live word highlighting in place; OCR text gets highlighting drawn from the OCR word boxes.

### 3.3 Optional "understand" tier (off by default)

For handwriting, photos of text, complex diagrams or "read me only the article, skip the ads",
a small local vision model (Qwen3-VL-2B class, ~2 GB) can be loaded on demand. It is never needed
for ordinary text and is never kept in memory.

### 3.4 Honest limits

- Protected content (DRM video, some banking apps) captures as black; Windows blocks it by design.
- Apps with no accessibility tree and stylised fonts rely on OCR quality.
- Aether never simulates Ctrl+C to grab text, because that would overwrite the user's clipboard.

### 3.5 How quality is measured

A test set of screenshots from real apps (browser, Word, PDF, terminal, game UI, dark mode, small
text, two-column pages) with the correct text. Every change to extraction is scored by character
error rate and reading-order errors; per-app memory learns from re-captures and user corrections.

## 4. Voice worker (OpenVox)

- Python 3.11+ with `openvox[tts]` (CPU) or `openvox[tts-gpu]`, Kokoro voices (28 built-in,
  24 kHz), `.ovx` cloned voices through `VoiceCloneEngine`.
- Uses `TTSEngine.stream()` and sends raw PCM chunks to the core. The core owns playback, so
  `stop` is immediate.
- The core tells the worker **which device to use per request** (§5) instead of relying on
  OpenVox's one-time `device="auto"` benchmark.
- Lifecycle: not running → started on first request → model kept loaded for N minutes
  (setting, default 5) → model unloaded → process exits. "Instant mode" keeps it warm for
  people who prefer speed over memory.
- Packaged as an embedded Python so users don't need Python installed.

**Later, if needed:** Kokoro also runs on ONNX Runtime. A Rust-native path (ONNX Runtime with
DirectML) would remove Python from the common case entirely. Worth measuring once v1 works;
OpenVox stays the engine for cloning and advanced voices either way.

---

## 5. The "smart" parts (small, explainable, cheap)

Intelligence is spread across small decisions. None of it needs a large model running.

**Resource arbiter (GPU ↔ CPU).** Runs only when a speech request arrives:
- Reads cheap signals at that moment: free GPU memory (`IDXGIAdapter3::QueryVideoMemoryInfo`),
  GPU engine load (Windows performance counters, one sample), whether a full-screen game or
  presentation is running (`SHQueryUserNotificationState`), battery state.
- Chooses a device. Kokoro is small (≈82M parameters), so CPU is a perfectly good fallback.
- Records how long the request actually took on that device under those conditions, and uses
  that history next time (a simple running average per condition). It learns this machine.
- Switches device only **between sentences**, never mid-audio.
- Releases GPU memory as soon as the worker goes idle.

**Per-app memory.** Aether remembers, per app, which extraction method worked and the user's
preferred speed and voice. A PDF reader that always needs OCR goes straight to OCR next time.

**Language detection.** Picks a matching voice automatically when the text isn't English.

**Text understanding.** Rule-based clean-up first (fast, predictable). An optional small local
model for summarise-then-read or "read only the main article" can come later, loaded on demand.

---

## 6. Agents: one command bus

Every feature is a command on the bus: `read.region`, `read.text`, `speech.pause`,
`speech.stop`, `voices.list`, `voice.set`, `status.get`, events such as `speech.word`.

- **Transport:** a named pipe (local only, Windows ACL restricted to the user).
- **MCP:** `aether-mcp.exe` is a stdio MCP server that agents launch; it maps MCP tools to
  bus commands.
- **HTTP/WebSocket:** optional, off by default, localhost only, token required.
- **Permissions:** each agent gets a token with scopes. `speak` is harmless; `read.screen`
  asks the user once per agent; `act.input` (later) asks every session and shows the banner.

OpenVox's own `VoiceAgent` (mic → STT → LLM → TTS) powers **Listen** mode; it is a voice
conversation loop, not a desktop-control API, so the command bus above stays separate.

---

## 7. Act (computer use): design for later

Build the hands and eyes; let the brain be swappable.

- **Observe:** UI Automation tree of the foreground window (names, roles, bounds) plus a
  screenshot. The tree alone handles most actions: clicking a button by name is faster and more
  reliable than finding it in pixels.
- **Act:** a deterministic executor (`SendInput`, UIA `Invoke`, `SetValue`, scroll, keys).
- **Verify:** re-observe after each step; check the expected change happened.
- **Brain, pluggable:**
  - an external agent over MCP (Claude, Codex, others), which is where most of the quality comes from;
  - a cloud model with the user's own key, for complex tasks;
  - a small local vision model (Qwen3-VL-2B class or GUI-Owl/UI-TARS 2B class) for simple offline tasks,
    loaded only while acting.
- **Reality check (Dec 2026):** the top OSWorld-Verified scores (~85–86%) come from very large
  models (Qwen3.8-Max is a 2.4T-parameter mixture-of-experts; Claude's are hosted). The best
  open-weight results come from 27B–35B models, which need far more than 8 GB of VRAM. 2B models
  score in the 40s. Local Act is for simple tasks; quality comes from the external brain.
- **Safety, non-negotiable:** always-visible Ember banner; `Esc` stops instantly; any real mouse
  movement by the user pauses the agent; approvals before send, delete, purchase or install;
  never types into password fields; full action log.

---

## 8. Resource budgets (targets to measure against)

| State | RAM | CPU | GPU |
|---|---|---|---|
| Idle (core only) | ≤ 15 MB | 0% | none |
| Capture overlay open | ≤ 30 MB | brief spike | none |
| Speaking (worker warm, GPU) | core + worker ≈ model size | low | small VRAM, released on idle |
| Speaking (CPU) | same | moderate, capped thread count | none |
| Studio open | + Studio and WebView2 processes (measured in Stage 5) | low | none; exits when closed |

---

## 9. Repository layout

```
Aether/
├─ crates/
│  ├─ aether-core/        resident process (tray, hotkeys, overlay, capture, playback, bus)
│  ├─ aether-extract/     UI Automation + Windows OCR + clean-up
│  ├─ aether-arbiter/     GPU/CPU decisions and learning
│  ├─ aether-protocol/    command and event types shared by everything
│  └─ aether-mcp/         stdio MCP bridge
├─ voice/                 Python worker around OpenVox
├─ studio/                Tauri 2 + React + shadcn/ui: settings app (on demand)
├─ brand/                 logo SVGs, icons, tokens
├─ installer/
└─ docs/
```

---

## 10. Roadmap ("done" means measured, not just written)

Status on 2026-12-17:

| Stage | Status | Evidence |
|---|---|---|
| 1. Core: tray, hotkeys, single instance, start at sign-in | **Done** | idle 12 MB working set, 0 ms CPU over 20 s |
| 2. Capture + extraction | **Done, OCR-only** (decided 2026-12-17) | full box 273–425 ms; boxes snap to whole words via OCR word boxes; UIA kept only for "read selected text" |
| 3. Voice: OpenVox worker, streaming, instant stop | **Done** | first audio ≈1.0–1.2 s warm on CPU |
| 4. Arbiter | **Done for the agent's model; voice still CPU-only** | one arbiter, per-workload learned speeds (device-stats.json, device-stats-llm.json); LFM 133 tok/s CUDA vs ~40 tok/s CPU; no GPU onnxruntime for the voice yet |
| 5. Studio (shadcn/ui) + flyout, reading bar, gestures, barge-in | **Built** | Studio 3.2 MB exe, ~186 MB private while open; barge-in: no false stops; a real spoken interruption not yet tested |
| 6. Agents | **Built-in assistant done; MCP bridge not started** | Needle 3 router (~0.1 s, confidence-gated) + LFM2.5-1.2B-Thinking via llama.cpp (CPU/CUDA by arbiter); skills in voice/skills; one conversation in conversation.db; first-run download with pinned SHA-256 |
| 7. Listen mode | Not started | |
| 8. Act mode (clicking and typing in apps) | Not started; the assistant acts through skills, not the mouse | |
| 9. Installer (Zashirack) | Separate repo and session | |
