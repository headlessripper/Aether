import { invoke } from "@tauri-apps/api/core";
import { ArrowLeft, ArrowRight, AudioLines, BatteryWarning, Brain, Check, Download, Keyboard, MessageSquare, Mic, Play, ScanText, ShieldCheck } from "lucide-react";
import { useEffect, useState, type ComponentType, type ReactNode } from "react";
import { Row, Section } from "@/components/setting";
import { Mark } from "@/components/mark";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { Switch } from "@/components/ui/switch";
import { describeVoice, preview, type Settings } from "@/lib/aether";
import { cn } from "@/lib/utils";
import { VoiceIdentity } from "@/voice-identity";

/** First run: what Aether does, a voice, the shortcuts, the microphone, a few choices. Every step can be skipped. */
const inTauri = "__TAURI_INTERNALS__" in window;
const VOICES = ["af_heart", "af_bella", "am_michael", "bf_emma", "bm_george", "am_adam"];
const SAMPLE = "Aether reads anything on your screen out loud. Drag over this paragraph after pressing the reading shortcut, or select it and press the selection shortcut, and it will read it to you in the voice you picked.";
type Setup = { ready: boolean; progress: { step?: string; percent?: number; done_mb?: number; total_mb?: number; error?: string; finished?: boolean } | null };

function Keys({ combo }: { combo: string }) {
  return (
    <span className="inline-flex items-center gap-1">
      {combo.split("+").map((k, i) => <Kbd key={i}>{k}</Kbd>)}
    </span>
  );
}

function Feature({ icon: Icon, title, children }: { icon: ComponentType<{ className?: string }>; title: string; children: ReactNode }) {
  return (
    <div className="rounded-xl border bg-card p-4">
      <Icon className="mb-2 size-4 text-foreground/80" />
      <div className="text-[13.5px] font-medium">{title}</div>
      <div className="mt-1 text-[12.5px] leading-relaxed text-muted-foreground">{children}</div>
    </div>
  );
}

export function Onboarding({ s, set, onDone }: { s: Settings; set: (p: Partial<Settings>) => void; onDone: (go?: "assistant" | "voice") => void }) {
  const [step, setStep] = useState(0);
  const [setup, setSetup] = useState<Setup | null>(null);
  const say = (text: string, voice = s.voice) => { void preview(text, voice, s.speed || 1); };

  useEffect(() => {
    if (!inTauri) return;
    const poll = () => invoke<Setup>("setup_status").then(setSetup).catch(() => {});
    poll();
    const t = window.setInterval(poll, 2000);
    return () => window.clearInterval(t);
  }, []);

  const finish = (go?: "assistant" | "voice") => {
    set({ onboarded: true });
    onDone(go);
  };

  const steps: { title: string; body: ReactNode }[] = [
    {
      title: "Welcome to Aether",
      body: (
        <>
          <p className="text-[14px] leading-relaxed text-muted-foreground">
            Aether reads, listens and helps, on this PC. It takes about two minutes to set up. You can change all of it later in Studio.
          </p>
          <div className="grid grid-cols-2 gap-3">
            <Feature icon={ScanText} title="Reads anything">Text on screen, in any app or image, out loud.</Feature>
            <Feature icon={AudioLines} title="Talk to it">Ask out loud, and it answers out loud. Interrupt it any time.</Feature>
            <Feature icon={Keyboard} title="Types for you">Dictate into any app, and edit by voice: “delete that”, “replace X with Y”.</Feature>
            <Feature icon={MessageSquare} title="Gets things done">Finds your files, changes settings, looks things up, and remembers what you tell it.</Feature>
          </div>
          <div className="flex items-start gap-2.5 rounded-xl border bg-card p-4 text-[12.5px] text-muted-foreground">
            <ShieldCheck className="mt-0.5 size-4 shrink-0 text-foreground/80" />
            Voices, speech recognition and the assistant run on this PC. Your recordings, voiceprint and memories never leave it.
          </div>
        </>
      ),
    },
    {
      title: "Pick a voice",
      body: (
        <>
          <p className="text-[14px] text-muted-foreground">Press play to hear each one. Aether reads and answers in this voice.</p>
          <div className="grid grid-cols-2 gap-2">
            {VOICES.map((v) => {
              const d = describeVoice(v);
              const chosen = s.voice === v;
              return (
                <div key={v} className={cn("flex items-center gap-3 rounded-xl border bg-card px-3 py-2.5", chosen && "border-foreground/40")}>
                  <button aria-label={`Play ${d.name}`} onClick={() => say(`Hi, I'm ${d.name}. This is how I sound.`, v)}
                    className="grid size-8 place-items-center rounded-full border hover:bg-accent">
                    <Play className="size-3.5" />
                  </button>
                  <div className="min-w-0 flex-1">
                    <div className="text-[13.5px]">{d.name}</div>
                    <div className="text-[12px] text-muted-foreground">{d.language} · {d.gender}</div>
                  </div>
                  <Button size="sm" variant={chosen ? "secondary" : "ghost"} onClick={() => set({ voice: v })}>
                    {chosen ? <><Check className="size-3.5" /> Chosen</> : "Choose"}
                  </Button>
                </div>
              );
            })}
          </div>
        </>
      ),
    },
    {
      title: "Try reading",
      body: (
        <>
          <p className="text-[14px] text-muted-foreground">These work in every app, whenever Aether is in the tray.</p>
          <Section title="Shortcuts">
            <Row label="Read part of the screen" description="Then drag over what you want read."><Keys combo={s.hotkey_read_region} /></Row>
            <Row label="Read the selected text"><Keys combo={s.hotkey_read_selection} /></Row>
            <Row label="Pause or stop" description="Esc stops too."><Keys combo={s.hotkey_pause} /></Row>
            <Row label="Talk to Aether"><Keys combo={s.hotkey_voice} /></Row>
            <Row label="Dictate into the app you're in"><Keys combo={s.hotkey_dictate} /></Row>
          </Section>
          <div className="rounded-xl border border-dashed p-4 text-[14px] leading-relaxed">{SAMPLE}</div>
          <p className="text-[12.5px] text-muted-foreground">Try it on the paragraph above: press <Keys combo={s.hotkey_read_region} /> and drag over it.</p>
        </>
      ),
    },
    {
      title: "Register your voice",
      body: (
        <>
          <p className="text-[14px] leading-relaxed text-muted-foreground">
            Read six short sentences aloud, about a minute. Aether learns what you sound like, so it answers and types for you, not for a video,
            the TV or someone else in the room. It also checks your microphone as you go. Only a voiceprint is kept on this PC; the recordings are deleted.
          </p>
          <VoiceIdentity s={s} set={set} autoOn />
          <p className="text-[12.5px] text-muted-foreground">Somewhere noisy, or no microphone right now? Continue, and register later in Studio › Voice.</p>
        </>
      ),
    },
    {
      title: "Talking to Aether",
      body: (
        <>
          <p className="text-[14px] text-muted-foreground">
            Press <Keys combo={s.hotkey_voice} /> and just talk. Aether answers when you pause; talk over it to interrupt.
          </p>
          <Section title="Hands-free">
            <Row label="Listen for “Hey Aether”" description="Start talking without a shortcut. Listening happens on this PC; nothing is sent anywhere.">
              <Switch checked={s.listen_wake} onCheckedChange={(v) => set({ listen_wake: v })} />
            </Row>
          </Section>
          <div className="grid grid-cols-2 gap-3">
            <Feature icon={MessageSquare} title="Ask and get things done">
              “What's my battery at?” · “Find the PDF I downloaded yesterday” · “Turn the volume down” · “Who won the match last night?”
            </Feature>
            <Feature icon={Keyboard} title="Dictate into any app">
              Say “take dictation”, then talk. Punctuation by voice (“comma”, “new paragraph”). Fix by voice: “delete that”, “replace Pria with Priya”, “make that more formal”. Say “stop dictating” when done.
            </Feature>
            <Feature icon={Brain} title="It remembers">
              “Remember that my sister is called Priya.” Later: “When is Priya's birthday?” Say “what do you remember about me?” or “forget …” any time.
            </Feature>
            <Feature icon={BatteryWarning} title="It speaks up">
              Aether tells you out loud when the battery is low or the drive is nearly full, and reads typed answers aloud if you like.
            </Feature>
          </div>
        </>
      ),
    },
    {
      title: "A few choices",
      body: (
        <>
          <Section title="Aether speaks">
            <Row label="Read answers aloud" description="When you type a question in Studio, the answer is spoken too. Stop it any time.">
              <Switch checked={s.speak_answers !== false} onCheckedChange={(v) => set({ speak_answers: v })} />
            </Row>
            <Row label="Speak important alerts" description="Low battery, a nearly full drive, memory running out.">
              <Switch checked={s.spoken_alerts !== false} onCheckedChange={(v) => set({ spoken_alerts: v })} />
            </Row>
          </Section>
          <Section title="Assistant">
            <Row label="Remember between conversations" description="What you ask it to remember and what you tell it about yourself. You can see and delete it all.">
              <Switch checked={s.assistant_memory !== false} onCheckedChange={(v) => set({ assistant_memory: v })} />
            </Row>
            <Row label="Use the web" description="Look things up in a private browser. Questions about your files never leave this PC.">
              <Switch checked={s.allow_web} onCheckedChange={(v) => set({ allow_web: v })} />
            </Row>
          </Section>
          <Section title="Startup">
            <Row label="Start with Windows" description="Aether waits in the tray. About 12 MB of memory while idle.">
              <Switch checked={s.start_with_windows} onCheckedChange={(v) => set({ start_with_windows: v })} />
            </Row>
          </Section>
        </>
      ),
    },
    {
      title: "You're set",
      body: (
        <>
          <p className="text-[14px] leading-relaxed text-muted-foreground">
            Aether is in the tray. Press <Keys combo={s.hotkey_voice} /> to talk, or <Keys combo={s.hotkey_read_region} /> to read. Studio is where everything can be changed.
          </p>
          {setup && !setup.ready && (
            <div className="flex items-start gap-2.5 rounded-xl border bg-card p-4 text-[12.5px] text-muted-foreground">
              <Download className="mt-0.5 size-4 shrink-0 text-foreground/80" />
              <div>
                The assistant's models are still downloading{setup.progress?.percent != null ? ` (${setup.progress.percent}%${setup.progress.total_mb ? ` of ${(setup.progress.total_mb / 1000).toFixed(1)} GB` : ""})` : ""}. Reading, voices and dictation work now; the assistant can answer once it finishes.
              </div>
            </div>
          )}
          <div className="flex gap-2">
            <Button onClick={() => finish("voice")}><Mic className="size-3.5" /> Talk to Aether</Button>
            <Button variant="outline" onClick={() => finish("assistant")}><MessageSquare className="size-3.5" /> Open the assistant</Button>
          </div>
        </>
      ),
    },
  ];

  // Aether introduces itself, and says the last step out loud.
  useEffect(() => {
    if (step === 0) say("Hi, I'm Aether. Let's get you set up.");
    if (step === steps.length - 1) say(`You're all set. Press ${s.hotkey_voice.replace(/\+/g, " ")} whenever you want to talk to me.`);
  }, [step]); // eslint-disable-line react-hooks/exhaustive-deps

  const last = step === steps.length - 1;
  return (
    <div className="mx-auto flex h-full w-full max-w-[640px] flex-col px-10 pt-6 pb-8">
      <div className="mb-6 flex items-center gap-3">
        <Mark className="size-6 text-foreground" />
        <div className="flex flex-1 gap-1.5">
          {steps.map((_, i) => (
            <span key={i} className={cn("h-1 flex-1 rounded-full", i <= step ? "bg-foreground/70" : "bg-white/10")} />
          ))}
        </div>
        {!last && <Button variant="ghost" size="sm" onClick={() => finish()}>Skip setup</Button>}
      </div>
      <h1 className="mb-4 text-[24px] font-semibold tracking-[-0.01em]">{steps[step].title}</h1>
      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto pb-4">{steps[step].body}</div>
      {!last && (
        <div className="flex items-center justify-between pt-4">
          <Button variant="ghost" size="sm" disabled={step === 0} onClick={() => setStep(step - 1)}><ArrowLeft className="size-3.5" /> Back</Button>
          <Button size="sm" onClick={() => setStep(step + 1)}>Continue <ArrowRight className="size-3.5" /></Button>
        </div>
      )}
    </div>
  );
}
