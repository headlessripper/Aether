import { Check, FolderOpen, Play, Power, Square } from "lucide-react";
import { invoke } from "@tauri-apps/api/core";
import { useEffect, useMemo, useState } from "react";
import { HotkeyInput } from "@/components/hotkey-input";
import { PageHeader, Row, Section } from "@/components/setting";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { describeVoice, openFolder, preview, startCore, stopPreview, useStatus, useVoices, type Settings } from "@/lib/aether";
import { cn } from "@/lib/utils";
import { SpeechTest } from "@/speech-test";
import { DictationSettings } from "@/dictation-settings";
import { VoiceIdentity } from "@/voice-identity";
import { MemorySettings } from "@/memory-settings";
import { UpdatesSection } from "@/updates";

type PageProps = { s: Settings; set: (p: Partial<Settings>) => void };

const speedLabel = (v: number) => `${Number.isInteger(v * 10) ? v.toFixed(1) : v.toFixed(2)}×`;

export function GeneralPage({ s, set }: PageProps) {
  return (
    <>
      <PageHeader title="General" description="How you start Aether, and the shortcuts and gestures it listens for." />
      <div className="space-y-8">
        <Section title="Shortcuts" description="Work in any app. Click a shortcut to record a new one.">
          <Row label="Read an area" description="Drag over text, or click a paragraph.">
            <HotkeyInput value={s.hotkey_read_region} onChange={(v) => set({ hotkey_read_region: v })} />
          </Row>
          <Row label="Read selected text" description="Reads what you've highlighted in the app in front.">
            <HotkeyInput value={s.hotkey_read_selection} onChange={(v) => set({ hotkey_read_selection: v })} />
          </Row>
          <Row label="Pause or resume">
            <HotkeyInput value={s.hotkey_pause} onChange={(v) => set({ hotkey_pause: v })} />
          </Row>
        </Section>
        <Section title="Voice" description="One voice widget. Talk and Aether answers; say “take dictation” (or use the Dictate shortcut) and your words are typed into the app you're in.">
          <Row label="Talk to Aether" description="Opens the voice widget. Talk; Aether answers out loud. Talk over it to interrupt.">
            <HotkeyInput value={s.hotkey_voice} onChange={(v) => set({ hotkey_voice: v })} />
          </Row>
          <Row label="Dictate" description="Opens the voice widget typing what you say into the app you're in.">
            <HotkeyInput value={s.hotkey_dictate} onChange={(v) => set({ hotkey_dictate: v })} />
          </Row>
          <Row label="Listen for “Hey Aether”" description="Say “Hey Aether” or “Hey Aether, take dictation” any time. Audio is checked on this PC and thrown away; the microphone stays on, and Windows shows it.">
            <Switch checked={s.listen_wake} onCheckedChange={(v) => set({ listen_wake: v })} />
          </Row>
        </Section>

        <Section title="Without the keyboard" description="Ways to use Aether when you don't remember a shortcut.">
          <Row label="Triple-click to read" description="Triple-click anywhere to open drag-to-read.">
            <Switch checked={s.triple_click} onCheckedChange={(v) => set({ triple_click: v })} />
          </Row>
          <Row label="Stop when I speak" description="Reading stops when you start talking. The microphone is used only while Aether reads, with echo cancellation so it doesn't hear itself.">
            <Switch checked={s.stop_by_voice} onCheckedChange={(v) => set({ stop_by_voice: v })} />
          </Row>
          <Row label="Esc stops reading" description="Esc still reaches the app you're using.">
            <Switch checked={s.esc_stops} onCheckedChange={(v) => set({ esc_stops: v })} />
          </Row>
          <Row label="Reading bar" description="A small bar with Pause and Stop while Aether reads.">
            <Switch checked={s.show_reading_bar} onCheckedChange={(v) => set({ show_reading_bar: v })} />
          </Row>
        </Section>

        <Section title="Startup">
          <Row label="Start with Windows" description="Aether waits in the tray after you sign in. It uses about 12 MB and no CPU while idle.">
            <Switch checked={s.start_with_windows} onCheckedChange={(v) => set({ start_with_windows: v })} />
          </Row>
          <Row label="Show the tray icon" description="When hidden, open Aether again from the Start menu to bring it back.">
            <Switch checked={s.show_tray_icon} onCheckedChange={(v) => set({ show_tray_icon: v })} />
          </Row>
        </Section>

        <Section title="Alerts" description="Aether tells you out loud when something needs you soon. Each alert also shows as a notification.">
          <Row label="Speak important alerts" description="Battery at 20, 10 and 5 percent while unplugged, the system drive almost full, memory almost full. Waits while Aether is reading or a game is full screen, unless it can't wait.">
            <Switch checked={s.spoken_alerts !== false} onCheckedChange={(v) => set({ spoken_alerts: v })} />
          </Row>
        </Section>

        <Section title="Appearance">
          <Row label="Glass effects" description="Translucent panels. Turns off automatically when Windows transparency effects are off.">
            <Switch checked={s.glass} onCheckedChange={(v) => set({ glass: v })} />
          </Row>
        </Section>
      </div>
    </>
  );
}

const SAMPLE = "Aether reads anything on your screen. Pick the voice that sounds best to you.";

export function VoicePage({ s, set }: PageProps) {
  const voices = useVoices();
  const [text, setText] = useState(SAMPLE);
  const [playing, setPlaying] = useState<string | null>(null);
  const groups = useMemo(() => {
    const g = new Map<string, string[]>();
    for (const v of voices) {
      const lang = describeVoice(v).language;
      g.set(lang, [...(g.get(lang) ?? []), v]);
    }
    return [...g.entries()];
  }, [voices]);

  const play = async (voice: string) => {
    setPlaying(voice);
    const ok = await preview(text || SAMPLE, voice, s.speed);
    if (!ok) setPlaying(null);
    window.setTimeout(() => setPlaying((p) => (p === voice ? null : p)), 4000);
  };

  return (
    <>
      <PageHeader title="Voice" description="Choose how Aether sounds. Voices run on this PC with OpenVox, offline." />
      <div className="space-y-8">
        <Section title="Speed">
          <Row label="Reading speed" description="Applies everywhere unless an app has its own.">
            <div className="flex w-64 items-center gap-3">
              <Slider min={0.6} max={2} step={0.05} value={[s.speed]} onValueChange={([v]) => set({ speed: Math.round(v * 100) / 100 })} />
              <span className="w-12 text-right text-[13px] tabular-nums text-muted-foreground">{speedLabel(s.speed)}</span>
            </div>
          </Row>
        </Section>

        <DictationSettings s={s} set={set} />

        <VoiceIdentity s={s} set={set} />

        <SpeechTest />

        <Section title="Try it" description="Type anything, then press play on a voice.">
          <div className="p-3">
            <Textarea value={text} onChange={(e) => setText(e.target.value)} rows={2} className="resize-none border-0 bg-transparent text-[13.5px] shadow-none focus-visible:ring-0" />
          </div>
        </Section>

        {groups.map(([lang, list]) => (
          <Section key={lang} title={lang}>
            {list.map((v) => {
              const d = describeVoice(v);
              const selected = v === s.voice;
              return (
                <div key={v} className={cn("group flex h-14 items-center gap-3 px-4 transition-colors", selected ? "bg-accent" : "hover:bg-accent/60")}>
                  <Button
                    size="icon"
                    variant="outline"
                    className="size-8 rounded-full"
                    aria-label={playing === v ? `Stop ${d.name}` : `Play ${d.name}`}
                    onClick={() => (playing === v ? (stopPreview(), setPlaying(null)) : play(v))}
                  >
                    {playing === v ? <Square className="size-3 fill-current" /> : <Play className="size-3.5 fill-current" />}
                  </Button>
                  <button className="flex min-w-0 flex-1 items-center gap-3 text-left" onClick={() => set({ voice: v })}>
                    <div className="min-w-0 flex-1">
                      <div className="text-[13.5px] text-foreground">{d.name}</div>
                      <div className="text-[12px] text-muted-foreground">{d.gender}</div>
                    </div>
                    {selected ? (
                      <span className="flex items-center gap-1.5 text-[12px] text-foreground">
                        <Check className="size-3.5" /> In use
                      </span>
                    ) : (
                      <span className="text-[12px] text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100">Use this voice</span>
                    )}
                  </button>
                </div>
              );
            })}
          </Section>
        ))}
      </div>
    </>
  );
}

export function ReadingPage({ s, set }: PageProps) {
  const apps = Object.entries(s.apps ?? {});
  return (
    <>
      <PageHeader title="Reading" description="How Aether finds and cleans up the text you point at." />
      <div className="space-y-8">
        <Section title="Selection">
          <Row label="Snap to whole lines and words" description="A box that cuts through text reads whole words, and lines it mostly covers.">
            <Switch checked={s.snap_to_lines} onCheckedChange={(v) => set({ snap_to_lines: v })} />
          </Row>
        </Section>
        <Section title="How text is found" description="Automatic. Shown here so you know what Aether does.">
          <Row label="From the app" description="Exact text from the app itself, when it shares it (most apps do). Usually under 60 ms." />
          <Row label="From the screen (OCR)" description="For images, games and apps that don't share text, read from the pixels with Windows OCR. Usually 100–250 ms." />
          <Row label="Both" description="Parts the app doesn't share, such as text in pictures, are filled in from the screen." />
        </Section>
        <Section title="Per-app voices" description="Aether remembers a different voice or speed for an app when you set one.">
          {apps.length === 0 ? (
            <Row label={<span className="text-muted-foreground">No app has its own settings yet.</span>} />
          ) : (
            apps.map(([app, p]) => (
              <Row key={app} label={app} description={[p.voice && describeVoice(p.voice).name, p.speed && speedLabel(p.speed)].filter(Boolean).join(" · ")}>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    const next = { ...s.apps };
                    delete next[app];
                    set({ apps: next });
                  }}
                >
                  Remove
                </Button>
              </Row>
            ))
          )}
        </Section>
      </div>
    </>
  );
}

function Meter({ label, mb, hint, running }: { label: string; mb: number; hint: string; running: boolean }) {
  return (
    <div className="flex flex-col gap-1 p-4">
      <div className="flex items-center gap-2 text-[12.5px] text-muted-foreground">
        <span className={cn("size-1.5 rounded-full", running ? "bg-emerald-400" : "bg-muted-foreground/40")} />
        {label}
      </div>
      <div className="text-[22px] font-semibold tabular-nums tracking-tight">{running ? `${mb.toFixed(0)} MB` : "Off"}</div>
      <div className="text-[12px] text-muted-foreground">{hint}</div>
    </div>
  );
}

export function PerformancePage({ s, set }: PageProps) {
  const st = useStatus();
  const voice = st?.device_stats?.voice;
  const llm = st?.device_stats?.llm;
  const rt = (v?: number | null) => (v ? `${(1 / v).toFixed(1)}× real time` : "not measured yet");
  const tps = (v?: number | null) => (v ? `${Math.round(100 / v)} words/s` : "not measured yet");
  return (
    <>
      <PageHeader title="Performance" description="Aether stays small: only the tray part runs all the time. Everything else starts when needed and leaves when done." />
      <div className="space-y-8">
        <Section title="Right now" description="Memory in use, measured live.">
          <div className="grid grid-cols-3 divide-x divide-border">
            <Meter label="Aether (tray)" mb={st?.core.mb ?? 0} running={!!st?.core.running} hint="Always on" />
            <Meter label="Voice" mb={st?.voice.mb ?? 0} running={!!st?.voice.running} hint={`Unloads after ${s.voice_idle_minutes} min idle`} />
            <Meter label="Studio" mb={st?.studio.mb ?? 0} running={!!st?.studio.running} hint={`${st?.studio.count ?? 0} processes, closes with this window`} />
          </div>
          {st && !st.core.running && (
            <Row label="Aether isn't running" description="Start it to read, preview voices and apply changes.">
              <Button size="sm" onClick={() => startCore()}>
                <Power className="size-3.5" /> Start Aether
              </Button>
            </Row>
          )}
        </Section>

        <Section title="Compute">
          <Row label="Where voices run" description="Automatic picks CPU or GPU for each request from free graphics memory, battery and full-screen apps, and learns which is faster here.">
            <Select value={s.compute} onValueChange={(v) => set({ compute: v as Settings["compute"] })}>
              <SelectTrigger className="w-44">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="auto">Automatic</SelectItem>
                <SelectItem value="cpu">CPU only</SelectItem>
                <SelectItem value="gpu">GPU when available</SelectItem>
              </SelectContent>
            </Select>
          </Row>
          <Row label="Voice speed" description={`CPU: ${rt(voice?.rtf_cpu)} · GPU: ${rt(voice?.rtf_gpu)}`} />
          <GpuVoice />
          <Row label="Assistant speed" description={`CPU: ${tps(llm?.rtf_cpu)} · GPU: ${tps(llm?.rtf_gpu)}. The faster one is used, unless a game needs the GPU or you're on battery.`} />
          <Row label="Keep the voice loaded" description="Longer means faster starts; shorter frees memory sooner.">
            <div className="flex w-64 items-center gap-3">
              <Slider min={0} max={30} step={1} value={[s.voice_idle_minutes]} onValueChange={([v]) => set({ voice_idle_minutes: v })} />
              <span className="w-14 text-right text-[13px] tabular-nums text-muted-foreground">{s.voice_idle_minutes === 0 ? "Off" : `${s.voice_idle_minutes} min`}</span>
            </div>
          </Row>
        </Section>
      </div>
    </>
  );
}

export function AgentsPage({ s, set }: PageProps) {
  return (
    <>
      <PageHeader title="Agents" description="Aether's own assistant, and other AI agents such as Claude that can use Aether." />
      <div className="space-y-8">
        <Section title="Aether's assistant" description="Needle 3 handles quick commands in a tenth of a second; LFM2.5 Thinking plans, reads and answers. Both run on this PC.">
          <Row label="Use the web" description="Lets the assistant look things up and read web pages in its own private browser. Questions about your files never leave this PC.">
            <Switch checked={s.allow_web} onCheckedChange={(v) => set({ allow_web: v })} />
          </Row>
          <Row label="Let the assistant use apps (experimental)" description="Click, type and press keys in other apps when you ask it to. It can't see the screen yet, only what apps report and the text on screen, so it can act in the wrong place; it always works in the window it looked at, and Esc or moving the mouse stops it.">
            <Switch checked={!!s.assistant_can_act} onCheckedChange={(v) => set({ assistant_can_act: v })} />
          </Row>
        </Section>
        <MemorySettings s={s} set={set} />
        <AgentAccess s={s} set={set} />
      </div>
    </>
  );
}

export function AboutPage({ s, set }: PageProps) {
  const st = useStatus(10_000);
  return (
    <>
      <PageHeader title="About" description="Aether by Zashiron. Voices by OpenVox, running entirely on this PC." />
      <div className="space-y-8">
        <UpdatesSection s={s} set={set} />
        <Section title="Files">
          <Row label="Settings" description={st?.settings_path}>
            <Button variant="outline" size="sm" onClick={() => openFolder("config")}>
              <FolderOpen className="size-3.5" /> Open
            </Button>
          </Row>
          <Row label="Logs" description={st?.log_dir}>
            <Button variant="outline" size="sm" onClick={() => openFolder("logs")}>
              <FolderOpen className="size-3.5" /> Open
            </Button>
          </Row>
        </Section>
        <Section title="Privacy">
          <Row label="Everything runs on this PC" description="Reading, voices and the assistant's models run locally. The only network use is the assistant's web lookups (which you can turn off on the Agents page), model downloads, and the daily update check (which you can turn off above)." />
        </Section>
      </div>
    </>
  );
}


const SCOPES: { id: string; label: string; description: string; def: Scope }[] = [
  { id: "speak", label: "Speak", description: "Say things out loud in Aether's voice.", def: "allow" },
  { id: "assistant", label: "Ask Aether's assistant", description: "Hand a request to Aether's own assistant.", def: "allow" },
  { id: "web", label: "Web", description: "Search and read the web in Aether's private browser.", def: "allow" },
  { id: "screen", label: "See the screen", description: "Read the text on screen and list open windows.", def: "ask" },
  { id: "files", label: "Files", description: "Find your files and read them without opening them.", def: "ask" },
  { id: "pc", label: "PC controls", description: "Sound, brightness, theme, Settings pages, opening apps.", def: "ask" },
  { id: "act", label: "Use apps for you", description: "Click, type and press keys. A banner shows while it works; Esc stops it; it asks before sending, deleting or buying.", def: "off" },
];
type Scope = "allow" | "ask" | "off";

function AgentAccess({ s, set }: PageProps) {
  const [mcp, setMcp] = useState<{ python: string; script: string; claude_desktop: boolean } | null>(null);
  const [added, setAdded] = useState("");
  const scopes = (s.agent_scopes ?? {}) as Record<string, Scope>;
  const grants = Object.entries((s.agent_grants ?? {}) as Record<string, Record<string, string>>);
  useMemo(() => {
    if ("__TAURI_INTERNALS__" in window) void invoke<typeof mcp>("mcp_info").then(setMcp);
  }, []);
  const cmd = mcp ? `claude mcp add aether -- "${mcp.python}" "${mcp.script}"` : "";
  return (
    <>
      <Section title="What agents may do" description="Agents such as Claude connect through Aether's MCP server, on this PC only. “Ask” prompts you the first time each agent tries.">
        {SCOPES.map((sc) => (
          <Row key={sc.id} label={sc.label} description={sc.description}>
            <Select value={scopes[sc.id] ?? sc.def} onValueChange={(v) => set({ agent_scopes: { ...scopes, [sc.id]: v as Scope } })}>
              <SelectTrigger className="w-28"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="allow">Allow</SelectItem>
                <SelectItem value="ask">Ask first</SelectItem>
                <SelectItem value="off">Off</SelectItem>
              </SelectContent>
            </Select>
          </Row>
        ))}
      </Section>
      <Section title="Connect an agent">
        <Row label="Claude Desktop" description={added || "Adds Aether to Claude Desktop's MCP servers. Restart Claude Desktop afterwards."}>
          <Button variant="outline" size="sm" disabled={!mcp?.claude_desktop}
            onClick={() => void invoke<string>("add_to_claude_desktop").then(setAdded, (e) => setAdded(String(e)))}>
            {added ? <Check className="size-3.5" /> : null} Add
          </Button>
        </Row>
        <Row label="Claude Code and others" description="Run this once, or give any MCP client this command.">
          <Button variant="outline" size="sm" disabled={!cmd} onClick={() => void navigator.clipboard.writeText(cmd).then(() => setAdded("Command copied."))}>
            Copy command
          </Button>
        </Row>
        {cmd && <pre className="mt-1 overflow-x-auto rounded-md border bg-muted/40 px-3 py-2 text-[11.5px] text-muted-foreground">{cmd}</pre>}
      </Section>
      {grants.length > 0 && (
        <Section title="Agents you've answered">
          {grants.map(([agent, g]) => (
            <Row key={agent} label={agent} description={Object.entries(g).map(([k, v]) => `${SCOPES.find((x) => x.id === k)?.label ?? k}: ${v === "allow" ? "allowed" : "refused"}`).join(" · ")}>
              <Button variant="ghost" size="sm" onClick={() => { const next = { ...(s.agent_grants ?? {}) } as Record<string, unknown>; delete next[agent]; set({ agent_grants: next }); }}>
                Forget
              </Button>
            </Row>
          ))}
        </Section>
      )}
    </>
  );
}

function GpuVoice() {
  const [st, setSt] = useState<{ voice_gpu: boolean; progress: { step?: string; percent?: number; error?: string; finished?: boolean } | null } | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!("__TAURI_INTERNALS__" in window)) return;
    const poll = () => void invoke<typeof st>("setup_status").then(setSt);
    poll();
    const id = window.setInterval(poll, 1500);
    return () => window.clearInterval(id);
  }, []);
  const p = st?.progress;
  const running = busy && p && !p.finished && !p.error;
  return (
    <Row label="Voice on the GPU"
      description={st?.voice_gpu ? "Installed. The voice runs on the GPU when that's faster (it measures both)."
        : running ? `${p?.step ?? "Downloading"} · ${p?.percent ?? 0}%`
        : p?.error === "unsupported" ? "Needs an NVIDIA GPU with driver 580 or newer."
        : "About 2× faster speech on an NVIDIA GPU when it isn't throttled. A 565 MB download (440 MB on disk)."}>
      {!st?.voice_gpu && (
        <Button variant="outline" size="sm" disabled={!!running} onClick={() => { setBusy(true); void invoke("start_setup", { voiceGpu: true }); }}>
          {running ? "Downloading…" : "Download"}
        </Button>
      )}
    </Row>
  );
}
