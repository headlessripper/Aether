import { useState } from "react";
import { Kbd, KbdGroup } from "@/components/ui/kbd";
import { cn } from "@/lib/utils";

const MODS = ["Control", "Alt", "Shift", "Meta"];

/** Turns a keydown into Aether's hotkey text ("Ctrl+Alt+R"), or null if it isn't one. */
export function hotkeyFromEvent(e: KeyboardEvent | React.KeyboardEvent): string | null {
  if (MODS.includes(e.key)) return null;
  const mods = [e.ctrlKey && "Ctrl", e.altKey && "Alt", e.shiftKey && "Shift", e.metaKey && "Win"].filter(Boolean) as string[];
  if (mods.length === 0) return null; // global shortcuts need a modifier
  let key = e.code.startsWith("Key") ? e.code.slice(3) : e.code.startsWith("Digit") ? e.code.slice(5) : e.key;
  if (/^F\d{1,2}$/.test(e.code)) key = e.code;
  if (key === " ") key = "Space";
  if (key.length === 1) key = key.toUpperCase();
  return [...mods, key].join("+");
}

/** A click-to-record shortcut field. */
export function HotkeyInput({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const [recording, setRecording] = useState(false);
  return (
    <button
      type="button"
      onClick={() => setRecording(true)}
      onBlur={() => setRecording(false)}
      onKeyDown={(e) => {
        if (!recording) return;
        e.preventDefault();
        if (e.key === "Escape") return setRecording(false);
        const hk = hotkeyFromEvent(e);
        if (hk) {
          onChange(hk);
          setRecording(false);
        }
      }}
      className={cn(
        "flex h-8 min-w-36 items-center justify-center rounded-md border px-2.5 text-xs transition-colors outline-none",
        "border-input bg-input/30 hover:bg-input/50 focus-visible:ring-2 focus-visible:ring-ring/40",
        recording && "border-foreground/30 text-muted-foreground",
      )}
    >
      {recording ? (
        "Press a shortcut…"
      ) : (
        <KbdGroup>
          {value.split("+").map((k) => (
            <Kbd key={k}>{k}</Kbd>
          ))}
        </KbdGroup>
      )}
    </button>
  );
}
