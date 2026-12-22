import { Check, Cpu, Keyboard, X, Wrench } from "lucide-react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { VoiceOrb, type OrbState } from "./orb";
import { voiceAgain, answerConfirm, closeVoice, openVoice, sendNow, setMuted, stopSpeaking, useVoice, voiceBands, type VoicePhase, getVoice } from "./store";
import "./voice.css";

const LABEL: Record<VoicePhase, string> = {
  off: "Voice", starting: "Getting ready", listening: "Listening", hearing: "Listening", transcribing: "Getting that down",
  thinking: "Thinking", speaking: "Speaking",
};
const ORB: Record<VoicePhase, OrbState> = {
  off: "idle", starting: "idle", listening: "listening", hearing: "listening", transcribing: "working", thinking: "working", speaking: "speaking",
};
const STEP: Record<string, string> = {
  search_files: "Searched files", read_file: "Read a file", ask_my_files: "Read your documents", open_file: "Opened a file",
  web_search: "Searched the web", read_web_page: "Read a page", set_volume: "Volume", set_brightness: "Brightness",
  media_control: "Media", open_app: "Opened an app", open_windows_settings: "Settings", set_dark_mode: "Theme", pc_status: "Checked the PC",
  list_controls: "Looked at the window", click_control: "Clicked", type_text: "Typed", press_keys: "Pressed keys", focus_window: "Switched window",
};

const inTauri = "__TAURI_INTERNALS__" in window;
const orbSize = () => Math.round(Math.max(140, Math.min(240, window.innerHeight * 0.45, window.innerWidth * 0.6)));
const tail = (s: string, n: number) => (s.length > n ? "…" + s.slice(s.length - n).replace(/^\S*\s/, "") : s);

/** Voice mode, its own floating window (like the drag-to-read selector): where it is, the orb following the
 *  sound, live words, and three round controls. Drag it anywhere by its card. */
export function VoiceWidget() {
  return <VoiceOverlay widget onClose={() => { if (inTauri) void invoke("close_voice"); }} />;
}

export function VoiceOverlay({ onClose, widget = false }: { onClose: () => void; widget?: boolean }) {
  const v = useVoice();
    const [orb, setOrb] = useState(orbSize);
  const close = () => { closeVoice(); onClose(); };

  useEffect(() => {
    void openVoice();
    const fit = () => setOrb(orbSize());
    // Back from Windows Settings with the microphone allowed: try again.
    const retry = () => { if (/Microphone|microphone/.test(getVoice().error)) void openVoice(); };
    window.addEventListener("resize", fit);
    window.addEventListener("focus", retry);
    // Opened again while already open (hotkey pressed twice): listen again from the start.
    const again = inTauri ? listen<{ mode: "smart" | "talk" | "dictate"; ask: string }>("voice_again", ({ payload }) => voiceAgain(payload)) : null;
    return () => { again?.then((f) => f()); closeVoice(); window.removeEventListener("resize", fit); window.removeEventListener("focus", retry); };
  }, []);

  const primary = () => {
    const p = getVoice().phase;
    if (p === "speaking") stopSpeaking();
    else if (p === "hearing") sendNow();
    else setMuted(!getVoice().muted);
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.preventDefault(); close(); }
      else if (e.key === " ") { e.preventDefault(); primary(); }
      else if (e.key === "Enter") { e.preventDefault(); sendNow(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const paused = v.muted && v.phase !== "speaking";
  const phase: VoicePhase = paused ? "off" : v.phase;

  return (
    <div className={`vo vo-${phase}${widget ? " vo-widget" : ""}`} onMouseDown={(e) => { if (!widget && e.target === e.currentTarget) close(); }}>
      <div className="vo-card" role="dialog" aria-modal="true" aria-label="Voice mode" data-tauri-drag-region={widget || undefined}>
        <div className="vo-corner">
          {/* Where your words go is shown on the target window itself (an outline); here, only a short hint. */}
          {v.editable && v.target ? (
            <span className={`vo-chip vo-target${v.went === "typed" ? " on" : ""}`} title={`Dictation types into ${v.target}`}>
              <Keyboard className="size-3" /> {v.target}
            </span>
          ) : <span />}
          <button type="button" className="vo-x" aria-label="Leave voice mode" title="Leave voice mode (Esc)" onClick={close}>
            <X className="size-4" />
          </button>
        </div>

        <span className="vo-status" aria-live="polite" data-tauri-drag-region={widget || undefined}>
          <span className="vo-dot" />
          {paused ? "Paused" : v.muted ? "Muted" : v.went === "typed" && v.phase === "listening" ? "Typed · listening" : LABEL[v.phase]}
          {v.device && v.went !== "typed" && <span className="vo-chip ml-1"><Cpu className="size-3" /> {v.device.toUpperCase()}</span>}
        </span>

        {/* The orb sits in the exact centre; words appear under it only when there's something to say. */}
        <div className="vo-stage" data-tauri-drag-region={widget || undefined}>
          <VoiceOrb state={paused ? "idle" : ORB[v.phase]} levels={voiceBands} size={orb} />
        </div>

        <div className="vo-captions" style={{ top: `calc(50% + ${orb / 2 + 18}px)` }}>
          {v.heard && <p className="vo-heard">{tail(v.heard, 160)}</p>}
          {v.saying && <p className="vo-saying">{tail(v.saying.replace(/\*\*/g, ""), 220)}</p>}
          {v.steps.length > 0 && (
            <div className="vo-steps">
              {v.steps.map((s, i) => (
                <span key={i} className={`vo-step${s.ok ? "" : " bad"}`}><Wrench className="size-3" />{STEP[s.name] ?? s.name}</span>
              ))}
            </div>
          )}
          {v.confirm && (
            <div className="vo-ask">
              <Button size="sm" onClick={() => answerConfirm(true)}><Check className="size-3.5" /> Yes</Button>
              <Button size="sm" variant="outline" onClick={() => answerConfirm(false)}>No</Button>
            </div>
          )}
          {v.error && <p role="alert" className="vo-err">{v.error}</p>}
          {!v.error && v.room && <p className="vo-err" style={{ opacity: 0.85 }}>{v.room}</p>}
        </div>
      </div>
    </div>
  );
}
