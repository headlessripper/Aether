import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useEffect, useState } from "react";
import { Row, Section } from "@/components/setting";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import type { Settings } from "@/lib/aether";

/** Long-term memory: what the assistant remembers between conversations, all of it deletable. */
const inTauri = "__TAURI_INTERNALS__" in window;
type Item = { id: number; created: number; kind: string; text: string };
const KIND: Record<string, string> = { note: "You asked", about_you: "About you", conversation: "Asked" };

function ago(t: number) {
  const d = Date.now() / 1000 - t;
  if (d < 3600) return "just now";
  if (d < 86400) return "today";
  if (d < 2 * 86400) return "yesterday";
  if (d < 14 * 86400) return `${Math.floor(d / 86400)} days ago`;
  return new Date(t * 1000).toLocaleDateString();
}

export function MemorySettings({ s, set }: { s: Settings; set: (p: Partial<Settings>) => void }) {
  const [items, setItems] = useState<Item[] | null>(null);
  const [showAll, setShowAll] = useState(false);
  const on = s.assistant_memory !== false;
  const send = (msg: object) => (inTauri ? invoke("brain_send", { msg }) : Promise.resolve());

  useEffect(() => {
    if (!inTauri) return;
    const un = listen<Record<string, any>>("brain", ({ payload: e }) => {
      if (e?.ev === "memories") setItems(Array.isArray(e.items) ? e.items : []);
    });
    void send({ op: "memories" });
    return () => { void un.then((f) => f()); };
  }, []);

  const kept = (items ?? []).filter((i) => i.kind !== "conversation");
  const talk = (items ?? []).filter((i) => i.kind === "conversation");
  const shown = showAll ? [...kept, ...talk] : kept;

  return (
    <Section title="Memory" description="The assistant remembers what you ask it to (“remember that…”), what you tell it about yourself, and briefly what you asked. It stays on this PC. Say “forget…” or delete it here.">
      <Row label="Remember between conversations" description={on ? "Takes effect the next time the assistant starts." : "Off: nothing new is remembered and nothing is recalled."}>
        <Switch checked={on} onCheckedChange={(v) => set({ assistant_memory: v })} />
      </Row>
      {items !== null && (
        <Row label={items.length ? `${kept.length} remembered, ${talk.length} past questions` : "Nothing remembered yet"}
          description={items.length ? undefined : "Try saying “remember that my sister is called Priya”."}>
          {talk.length > 0 && <Button variant="ghost" size="sm" onClick={() => setShowAll(!showAll)}>{showAll ? "Hide questions" : "Show questions"}</Button>}
          {items.length > 0 && <Button variant="outline" size="sm" onClick={() => { if (confirm("Delete everything the assistant remembers? This can't be undone.")) void send({ op: "memory_clear" }); }}>Forget everything</Button>}
        </Row>
      )}
      {shown.map((i) => (
        <Row key={i.id} label={i.text} description={`${KIND[i.kind] ?? i.kind} · ${ago(i.created)}`}>
          <Button variant="ghost" size="sm" onClick={() => void send({ op: "memory_delete", mid: i.id })}>Delete</Button>
        </Row>
      ))}
    </Section>
  );
}
