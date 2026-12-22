import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useSyncExternalStore } from "react";
import { SILENT, type Levels } from "./audio";

/** Voice mode's state, after Herzian Code's: talk; Aether answers out loud when you pause; talk over it to
 *  interrupt. The audio itself runs natively in the assistant process (voice_session.py): the microphone goes
 *  through WebRTC echo cancellation (fed exactly what Aether plays), noise suppression and a Silero speech
 *  detector before Whistle hears it, and replies play from there too. This widget shows it and sends controls. */

export type VoicePhase = "off" | "starting" | "listening" | "hearing" | "transcribing" | "thinking" | "speaking";
export type Step = { name: string; ok: boolean };

export type VoiceMode = "smart" | "talk" | "dictate";
type Launch = { mode: VoiceMode; ask: string };

type State = {
  phase: VoicePhase;
  mode: VoiceMode;
  target: string;      // short name of the app your words would be typed into
  editable: boolean;   // a text field there has focus
  went: "" | "typed" | "asked";
  muted: boolean;
  heard: string;
  saying: string;
  steps: Step[];
  confirm: { cid: string; text: string } | null;
  error: string;
  device: string;
  aec: string;
  room: string;        // a microphone or room problem processing can't fix (clipping, echo, very quiet voice)
};

let state: State = { phase: "off", mode: "smart", target: "", editable: false, went: "", muted: false, heard: "", saying: "", steps: [], confirm: null, error: "", device: "", aec: "", room: "" };
const subs = new Set<() => void>();
function set(patch: Partial<State>) {
  state = { ...state, ...patch };
  subs.forEach((f) => f());
}
export const getVoice = () => state;
export function useVoice(): State {
  return useSyncExternalStore((f) => (subs.add(f), () => subs.delete(f)), () => state);
}

const inTauri = "__TAURI_INTERNALS__" in window;
const send = (msg: object) => (inTauri ? invoke("brain_send", { msg }) : Promise.resolve());

let level: Levels = SILENT;
let unlisten: Promise<() => void> | null = null;

function onEvent(e: Record<string, any>) {
  switch (e.ev) {
    case "level":
      level = { low: e.low, high: e.high, rms: e.rms };
      return;
    case "vstate": {
      const patch: Partial<State> = { phase: e.phase, target: e.target ?? "", editable: !!e.editable, went: e.went ?? "", heard: e.heard, saying: e.saying, muted: e.muted, aec: e.aec ?? "", room: e.room ?? "" };
      if (e.error) patch.error = e.error;
      if (e.phase === "hearing") { patch.steps = []; patch.error = ""; }
      set(patch);
      return;
    }
    case "tool":
      if (String(e.id).startsWith("v")) set({ steps: [...state.steps, { name: e.name, ok: !("error" in (e.result ?? {})) }] });
      return;
    case "model":
      set({ device: e.device === "unloaded" ? "" : e.device });
      return;
    case "confirm":
      set({ confirm: { cid: e.cid, text: e.text } });
      return;
    case "answer":
      if (state.confirm) set({ confirm: null });
      return;
    case "exited":
      if (state.phase !== "off") set({ error: "The assistant stopped. Close voice mode and open it again.", phase: "off" });
      return;
  }
}

export function answerConfirm(ok: boolean) {
  const c = state.confirm;
  if (!c) return;
  void send({ op: "confirm", cid: c.cid, ok });
  set({ confirm: null });
}

export async function openVoice(launch?: Launch) {
  const l: Launch = launch ?? (inTauri ? await invoke<Launch>("take_launch") : { mode: "smart", ask: "" });
  const mode: VoiceMode = l.mode === "dictate" ? "dictate" : l.mode === "talk" ? "talk" : "smart";
  set({ phase: "starting", mode, heard: l.ask || "", saying: "", steps: [], error: "", muted: false, confirm: null });
  if (inTauri && !unlisten) unlisten = listen<Record<string, any>>("brain", ({ payload }) => onEvent(payload));
  await unlisten;
  void send({ op: "voice_start", mode, ask: l.ask || "" });
}

/** Opened again while open (hotkey, "Hey Aether"): switch mode, and answer a spoken request. */
export function voiceAgain(l: Launch) {
  if (state.phase === "off") return void openVoice(l);
  setMode(l.mode === "dictate" ? "dictate" : l.mode === "talk" ? "talk" : "smart");
  if (l.ask) void send({ op: "ask", id: `v${Date.now()}`, text: l.ask, source: "voice", voice: true });
}

export function setMode(mode: VoiceMode) {
  set({ mode });
  void send({ op: "voice_mode", mode });
}

export const sendNow = () => void send({ op: "voice_send_now" });
export const stopSpeaking = () => void send({ op: "stop_speaking" });
export function setMuted(m: boolean) {
  set({ muted: m });
  void send({ op: "voice_mute", muted: m });
}

export function closeVoice() {
  void send({ op: "voice_stop" });
  level = SILENT;
  set({ phase: "off", heard: "", saying: "", steps: [], muted: false, confirm: null });
}

/** The orb follows your voice while it listens and Aether's while it speaks (levels measured natively). */
export const voiceBands = (): Levels => level;
export const micLevel = () => (state.muted ? 0 : level.rms);
