// Studio's bridge to Aether: settings (shared settings.json, the core reloads on save),
// voice previews through the running core, and live resource use.
import { invoke } from "@tauri-apps/api/core";
import { useCallback, useEffect, useRef, useState } from "react";

export type Settings = {
  voice: string;
  speed: number;
  start_with_windows: boolean;
  show_tray_icon: boolean;
  hotkey_read_region: string;
  hotkey_read_selection: string;
  hotkey_pause: string;
  hotkey_voice: string;
  hotkey_dictate: string;
  listen_wake: boolean;
  snap_to_lines: boolean;
  compute: "auto" | "cpu" | "gpu";
  voice_idle_minutes: number;
  python: string;
  triple_click: boolean;
  stop_by_voice: boolean;
  esc_stops: boolean;
  show_reading_bar: boolean;
  glass: boolean;
  allow_web: boolean;
  assistant_can_act?: boolean;
  dictation_style?: "clean" | "faithful";
  dictation_second_pass?: boolean;
  voice_identity?: "anyone" | "me";
  assistant_memory?: boolean;
  speak_answers?: boolean;
  spoken_alerts?: boolean;
  onboarded?: boolean;
  check_updates?: boolean;
  auto_update_download?: boolean;
  agent_scopes?: Record<string, "allow" | "ask" | "off">;
  agent_grants?: Record<string, unknown>;
  apps: Record<string, { speed?: number | null; voice?: string | null }>;
};

export const DEFAULTS: Settings = {
  voice: "af_heart",
  speed: 1,
  start_with_windows: true,
  show_tray_icon: true,
  hotkey_read_region: "Ctrl+Alt+R",
  hotkey_read_selection: "Ctrl+Alt+E",
  hotkey_pause: "Ctrl+Alt+P",
  hotkey_voice: "Ctrl+Alt+Space",
  hotkey_dictate: "Ctrl+Alt+D",
  listen_wake: false,
  snap_to_lines: true,
  compute: "auto",
  voice_idle_minutes: 5,
  python: "",
  triple_click: true,
  stop_by_voice: false,
  esc_stops: true,
  show_reading_bar: true,
  glass: true,
  allow_web: true,
  apps: {},
};

export type ProcessUse = { running: boolean; mb: number; private_mb: number; count: number };
export type Status = {
  core: ProcessUse;
  voice: ProcessUse;
  studio: ProcessUse;
  device_stats: { voice?: DeviceStat | null; llm?: DeviceStat | null } | null;
  settings_path: string;
  log_dir: string;
};
export type DeviceStat = { rtf_cpu?: number | null; rtf_gpu?: number | null; runs_cpu?: number; runs_gpu?: number };

const inTauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

async function call<T>(cmd: string, args?: Record<string, unknown>, fallback?: T): Promise<T> {
  if (!inTauri) return fallback as T; // `npm run dev` in a browser: show the UI with defaults
  return invoke<T>(cmd, args);
}

/** Settings with optimistic updates, saved shortly after the last change. */
export function useSettings() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [saved, setSaved] = useState<"idle" | "saving" | "saved" | "offline">("idle");
  const pending = useRef<Partial<Settings>>({});
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => {
    call<Partial<Settings>>("get_settings", undefined, {}).then((s) => setSettings({ ...DEFAULTS, ...s }));
  }, []);

  const update = useCallback((patch: Partial<Settings>) => {
    setSettings((s) => (s ? { ...s, ...patch } : s));
    pending.current = { ...pending.current, ...patch };
    setSaved("saving");
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(async () => {
      const p = pending.current;
      pending.current = {};
      const coreGotIt = await call<boolean>("save_settings", { patch: p }, true);
      setSaved(coreGotIt ? "saved" : "offline");
    }, 250);
  }, []);

  return { settings, update, saved };
}

export function useStatus(intervalMs = 2000) {
  const [status, setStatus] = useState<Status | null>(null);
  useEffect(() => {
    let alive = true;
    const tick = () =>
      call<Status | null>("status", undefined, null).then((s) => {
        if (alive) setStatus(s);
      });
    tick();
    const id = window.setInterval(tick, intervalMs);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [intervalMs]);
  return status;
}

export function useVoices(): string[] {
  const [voices, setVoices] = useState<string[]>([]);
  useEffect(() => {
    call<string[]>("voices", undefined, []).then((v) =>
      setVoices(v.length ? v : ["af_heart", "af_bella", "af_nicole", "af_sky", "am_adam", "am_michael", "bf_emma", "bf_isabella", "bm_george", "bm_lewis"]),
    );
  }, []);
  return voices;
}

export const preview = (text: string, voice: string, speed: number) => call<boolean>("preview", { text, voice, speed }, false);
export const stopPreview = () => call<boolean>("stop", undefined, false);
export const openFolder = (which: "logs" | "config" | "recordings") => call<void>("open_folder", { which });
export const startCore = () => call<boolean>("start_core", undefined, false);

const LANGS: Record<string, string> = {
  a: "American English",
  b: "British English",
  e: "Spanish",
  f: "French",
  h: "Hindi",
  i: "Italian",
  j: "Japanese",
  p: "Portuguese",
  z: "Mandarin",
};

/** "af_heart" → { name: "Heart", language: "American English", gender: "Female" } */
export function describeVoice(id: string) {
  const [code = "", ...rest] = id.split("_");
  const raw = rest.join(" ") || id;
  return {
    name: raw.charAt(0).toUpperCase() + raw.slice(1),
    language: LANGS[code[0]] ?? "Other",
    gender: code[1] === "f" ? "Female" : code[1] === "m" ? "Male" : "",
  };
}
