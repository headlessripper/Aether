import { invoke } from "@tauri-apps/api/core";
import { useEffect, useState } from "react";
import { Row, Section } from "@/components/setting";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import type { Settings } from "@/lib/aether";
import { SpeechTest } from "@/speech-test";

/** Your voice: enroll a voiceprint so voice mode can ignore other people and videos. */
const inTauri = "__TAURI_INTERNALS__" in window;

export function VoiceIdentity({ s, set, autoOn = false }: { s: Settings; set: (p: Partial<Settings>) => void; autoOn?: boolean }) {
  const [enrolled, setEnrolled] = useState(false);
  const [enrolling, setEnrolling] = useState(false);
  const refresh = () => { if (inTauri) void invoke<boolean>("voiceprint_status").then(setEnrolled); };
  useEffect(refresh, []);
  const forget = async () => {
    await invoke("recorder_send", { msg: { op: "forget_voice" } });
    window.setTimeout(() => { void invoke("recorder_send", { msg: { op: "quit" } }); refresh(); set({ voice_identity: "anyone" }); }, 600);
  };

  if (enrolling) {
    return <SpeechTest mode="enroll" autoStart onEnrolled={() => { refresh(); if (autoOn) set({ voice_identity: "me" }); }} onCancel={() => { setEnrolling(false); refresh(); }} />;
  }
  return (
    <Section title="Your voice" description="Aether can learn what you sound like, so it doesn't type or answer what a video or another person says. The voiceprint stays on this PC.">
      <Row label={enrolled ? "Your voice is enrolled" : "Teach Aether your voice"}
        description={enrolled ? "Record again if your microphone changes, or forget it to delete the voiceprint." : "Read six short sentences, about a minute. Only the voiceprint is kept, not the recordings."}>
        {enrolled && <Button variant="ghost" size="sm" onClick={() => void forget()}>Forget</Button>}
        <Button variant="outline" size="sm" disabled={!inTauri} onClick={() => setEnrolling(true)}>{enrolled ? "Record again" : "Start"}</Button>
      </Row>
      <Row label="Respond only to my voice" description={enrolled ? "Voice mode ignores speech that clearly isn't yours. Short or unclear speech still goes through." : "Enroll your voice first."}>
        <Switch checked={enrolled && s.voice_identity === "me"} disabled={!enrolled} onCheckedChange={(v) => set({ voice_identity: v ? "me" : "anyone" })} />
      </Row>
    </Section>
  );
}
