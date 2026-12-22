import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { ArrowUp, AudioLines, Check, Cpu, Download, FileText, Globe, Loader2, Play, RotateCcw, Settings2, Sparkles, Square, Volume2, VolumeX, Wrench, Zap } from "lucide-react";
import { useEffect, useRef, useState, type ComponentType } from "react";
import { Mark } from "@/components/mark";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { ErrorBoundary } from "@/components/error-boundary";
import { useSettings } from "@/lib/aether";

const inTauri = "__TAURI_INTERNALS__" in window;

type Step = { name: string; args: Record<string, unknown>; result: Record<string, unknown> };
type Turn = { role: "user" | "assistant"; text: string; by?: string; device?: string; ms?: number; steps?: Step[]; pending?: boolean; error?: boolean; confirm?: { cid: string; text: string } | null };
type Setup = { ready: boolean; progress: { step?: string; percent?: number; done_mb?: number; total_mb?: number; error?: string; finished?: boolean } | null };

const SKILL_ICON: Record<string, ComponentType<{ className?: string }>> = {
  search_files: FileText, read_file: FileText, ask_my_files: FileText, open_file: FileText,
  web_search: Globe, read_web_page: Globe, set_volume: Volume2, read_aloud: Volume2,
  open_windows_settings: Settings2, pc_status: Cpu,
};

const SKILL_LABEL: Record<string, string> = {
  search_files: "Searched files", read_file: "Read a file", ask_my_files: "Read your documents", open_file: "Opened a file",
  web_search: "Searched the web", read_web_page: "Read a web page", set_volume: "Changed the volume", set_brightness: "Changed brightness",
  media_control: "Controlled media", open_app: "Opened an app", open_windows_settings: "Opened Settings", set_dark_mode: "Changed the theme",
  lock_pc: "Locked the PC", pc_status: "Checked the PC", read_aloud: "Read aloud", stop_reading: "Stopped reading",
  read_screen_area: "Started drag-to-read", set_reading_speed: "Changed reading speed",
};

const SUGGESTIONS = ["What's my battery at?", "Find the PDFs I downloaded this week", "Turn the volume down a bit", "Who created the Rust language?"];

function send(msg: object) {
  return inTauri ? invoke("brain_send", { msg }) : Promise.resolve();
}

function SetupCard({ setup }: { setup: Setup }) {
  const p = setup.progress;
  const running = p && !p.finished && !p.error;
  return (
    <div className="rounded-xl border bg-card p-4">
      <div className="flex items-center gap-3">
        <Download className="size-4 text-muted-foreground" />
        <div className="flex-1">
          <div className="text-[13.5px]">{running ? "Getting Aether's assistant ready" : p?.error ? "The download stopped" : "The assistant needs a one-time download"}</div>
          <div className="text-[12.5px] text-muted-foreground">
            {running ? `${p.step} · ${p.done_mb} of ${p.total_mb} MB` : p?.error ? p.error : "About 1.4 GB with an NVIDIA GPU, 800 MB without. Simple commands already work."}
          </div>
        </div>
        {!running && (
          <Button size="sm" variant="outline" onClick={() => inTauri && invoke("start_setup")}>
            {p?.error ? "Try again" : "Download"}
          </Button>
        )}
      </div>
      {running && (
        <div className="mt-3 h-1 overflow-hidden rounded-full bg-muted">
          <div className="h-full rounded-full bg-foreground transition-[width] duration-500" style={{ width: `${p.percent ?? 0}%` }} />
        </div>
      )}
    </div>
  );
}

function StepChip({ s }: { s: Step }) {
  const Icon = SKILL_ICON[s.name] ?? Wrench;
  const failed = typeof s.result === "object" && s.result !== null && "error" in (s.result as Record<string, unknown>);
  const args = typeof s.args === "object" && s.args !== null ? (s.args as Record<string, unknown>) : {};
  const detail = (args.query ?? args.question ?? args.name ?? args.path ?? args.page ?? args.url) as string | undefined;
  return (
    <div className={cn("flex items-center gap-2 text-[12px] text-muted-foreground", failed && "text-destructive/80")}>
      <Icon className="size-3.5 shrink-0" />
      <span>{SKILL_LABEL[s.name] ?? s.name}</span>
      {detail && <span className="truncate text-muted-foreground/70">· {String(detail).slice(0, 70)}</span>}
    </div>
  );
}

function findLastPendingIndex(ts: Turn[]): number {
  for (let i = ts.length - 1; i >= 0; i--) {
    if (ts[i].role === "assistant" && ts[i].pending) return i;
  }
  return -1;
}

export function AssistantPage({ startVoice = false }: { startVoice?: boolean }) {
  return (
    <ErrorBoundary fallbackTitle="Assistant Encountered an Issue">
      <AssistantPageInner startVoice={startVoice} />
    </ErrorBoundary>
  );
}

function AssistantPageInner({ startVoice = false }: { startVoice?: boolean }) {
  const setVoice = (_: boolean) => { if (inTauri) void invoke("show_voice"); };
  useEffect(() => { if (startVoice) setVoice(true); }, [startVoice]);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [setup, setSetup] = useState<Setup>({ ready: true, progress: null });
  const [model, setModel] = useState<string>("");
  const [speaking, setSpeaking] = useState("");
  const { settings, update } = useSettings();
  const speakAnswers = settings?.speak_answers !== false;
  const end = useRef<HTMLDivElement>(null);

  // Safety timer against stuck busy state
  useEffect(() => {
    if (!busy) return;
    const timer = setTimeout(() => {
      setBusy(false);
      setTurns((ts) =>
        ts.map((t) =>
          t.pending ? { ...t, pending: false, text: "The request timed out. Please try asking again.", error: true } : t
        )
      );
    }, 90000);
    return () => clearTimeout(timer);
  }, [busy]);

  useEffect(() => {
    if (!inTauri) return;
    const un = listen<Record<string, any>>("brain", ({ payload: e }) => {
      if (!e || typeof e !== "object") return;
      if (e.ev === "history") {
        const hist: Turn[] = (Array.isArray(e.turns) ? e.turns : []).map((t: any) => ({
          role: t.role === "user" ? "user" : "assistant",
          text: typeof t.text === "string" ? t.text : String(t.text ?? ""),
          by: t.meta?.by,
          steps: [],
        }));
        // History can arrive while a question is in flight (the assistant takes ~10 s to start, and voice
        // turns refresh it): keep the question being answered instead of wiping it, which left the chat blank.
        setTurns((ts) => {
          const p = findLastPendingIndex(ts);
          if (p === -1) return hist;
          const q = p > 0 && ts[p - 1].role === "user" ? p - 1 : p;
          const asked = ts[q].role === "user" ? ts[q].text : "";
          const already = asked && hist.length && hist[hist.length - 1].role === "user" && hist[hist.length - 1].text === asked;
          return [...(already ? hist.slice(0, -1) : hist), ...ts.slice(q)];
        });
      } else if (e.ev === "tool") {
        setTurns((ts) => {
          const idx = findLastPendingIndex(ts);
          if (idx === -1) return ts;
          return ts.map((t, i) =>
            i === idx
              ? { ...t, steps: [...(t.steps ?? []), { name: String(e.name ?? ""), args: e.args ?? {}, result: e.result ?? {} }] }
              : t
          );
        });
      } else if (e.ev === "confirm") {
        setTurns((ts) => {
          const idx = findLastPendingIndex(ts);
          if (idx === -1) return ts;
          return ts.map((t, i) =>
            i === idx ? { ...t, confirm: { cid: String(e.cid ?? ""), text: String(e.text ?? "") } } : t
          );
        });
      } else if (e.ev === "route") {
        setTurns((ts) => {
          const idx = findLastPendingIndex(ts);
          if (idx === -1) return ts;
          return ts.map((t, i) => (i === idx ? { ...t, by: String(e.by ?? "") } : t));
        });
      } else if (e.ev === "speaking") {
        setSpeaking((cur) => (e.on ? String(e.id ?? "x") : cur === String(e.id ?? "") ? "" : cur));
      } else if (e.ev === "model") {
        setModel(e.device === "unloaded" ? "" : String(e.device ?? ""));
      } else if ((e.ev === "answer" || e.ev === "error") && String(e.id ?? "").startsWith("v")) {
        send({ op: "history", n: 30 }); // a voice-mode turn: show it in the chat too
      } else if (e.ev === "answer" || e.ev === "error") {
        const rawText = typeof e.text === "string" ? e.text : (e.error || e.message ? String(e.error || e.message) : "Done.");
        setTurns((ts) => {
          const idx = findLastPendingIndex(ts);
          if (idx === -1) {
            return [...ts, { role: "assistant", pending: false, text: rawText, by: e.by, device: e.device, ms: e.ms, error: e.ev === "error" }];
          }
          return ts.map((t, i) =>
            i === idx
              ? { ...t, pending: false, text: rawText, by: e.by, device: e.device, ms: e.ms, error: e.ev === "error" }
              : t
          );
        });
        setBusy(false);
      } else if (e.ev === "exited") {
        setTurns((ts) =>
          ts.map((t) =>
            t.pending
              ? { ...t, pending: false, text: t.text || "Assistant process stopped. Ask a question to restart it.", error: true }
              : t
          )
        );
        setBusy(false);
      }
    });

    send({ op: "history", n: 30 });
    const poll = () => invoke<Setup>("setup_status").then(setSetup).catch(() => {});
    poll();
    const id = window.setInterval(poll, 1500);
    return () => {
      un.then((f) => f());
      window.clearInterval(id);
    };
  }, []);

  // Braces matter: newer WebView2 returns a Promise from scrollIntoView, and React would call it as a cleanup.
  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [turns]);

  const ask = (q: string) => {
    const question = q.trim();
    if (!question || busy) return;
    setTurns((ts) => [...ts, { role: "user", text: question }, { role: "assistant", text: "", pending: true, steps: [] }]);
    setText("");
    setBusy(true);
    send({ op: "ask", id: String(Date.now()), text: question, source: "studio" }).catch((err) => {
      setTurns((ts) => {
        const idx = findLastPendingIndex(ts);
        if (idx === -1) return ts;
        return ts.map((t, i) => (i === idx ? { ...t, pending: false, text: String(err), error: true } : t));
      });
      setBusy(false);
    });
  };

  return (
    <div className="flex h-full min-h-0 flex-1 flex-col">
      <div className="flex items-center justify-between pb-4 shrink-0">
        <div>
          <h1 className="text-[22px] font-semibold tracking-[-0.01em]">Assistant</h1>
          <p className="mt-1 text-[13.5px] text-muted-foreground">Ask about your PC, your files or the web. It acts for you, and remembers across Studio, the tray and agents.</p>
        </div>
        <div className="flex items-center gap-2">
          {model && (
            <span className="flex items-center gap-1.5 rounded-md border px-2 py-1 text-[11.5px] text-muted-foreground">
              <Cpu className="size-3" /> {model.toUpperCase()}
            </span>
          )}
          {speaking ? (
            <Button variant="outline" size="sm" onClick={() => { void send({ op: "stop_speaking" }); setSpeaking(""); }}>
              <Square className="size-3 fill-current" /> Stop
            </Button>
          ) : (
            <Button variant="ghost" size="sm" title={speakAnswers ? "Answers are read aloud. Click to stop that." : "Answers are shown only. Click to read them aloud too."}
              onClick={() => update({ speak_answers: !speakAnswers })}>
              {speakAnswers ? <Volume2 className="size-3.5" /> : <VolumeX className="size-3.5" />} {speakAnswers ? "Speaking" : "Muted"}
            </Button>
          )}
          <Button variant="outline" size="sm" onClick={() => setVoice(true)}>
            <AudioLines className="size-3.5" /> Voice
          </Button>
          <Button variant="ghost" size="sm" disabled={busy} onClick={() => send({ op: "reset" })}>
            <RotateCcw className="size-3.5" /> New chat
          </Button>
        </div>
      </div>

      {!setup.ready && <SetupCard setup={setup} />}

      <div className="min-h-0 flex-1 overflow-y-auto py-4">
        {turns.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center gap-6 text-center">
            <Mark className="size-9 text-foreground/80" />
            <div className="grid w-full max-w-md grid-cols-2 gap-2">
              {SUGGESTIONS.map((s) => (
                <button key={s} onClick={() => ask(s)} className="rounded-lg border bg-card px-3 py-2.5 text-left text-[12.5px] text-muted-foreground transition-colors hover:bg-accent hover:text-foreground">
                  {s}
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="space-y-5">
            {turns.map((t, i) =>
              t.role === "user" ? (
                <div key={i} className="flex justify-end">
                  <div className="max-w-[80%] rounded-2xl rounded-br-md bg-secondary px-3.5 py-2 text-[13.5px]">{String(t.text ?? "")}</div>
                </div>
              ) : (
                <div key={i} className="max-w-[88%] space-y-2">
                  {(t.steps?.length ?? 0) > 0 && (
                    <div className="space-y-1 border-l pl-3">
                      {t.steps!.map((s, j) => (
                        <StepChip key={j} s={s} />
                      ))}
                    </div>
                  )}
                  {t.confirm && (
                    <div className="flex items-center gap-2 rounded-lg border bg-card px-3 py-2 text-[13px]">
                      <span className="flex-1">{t.confirm.text}</span>
                      <Button size="sm" onClick={() => { send({ op: "confirm", cid: t.confirm!.cid, ok: true }); setTurns((ts) => ts.map((x) => (x.confirm?.cid === t.confirm?.cid ? { ...x, confirm: null } : x))); }}>
                        <Check className="size-3.5" /> Allow
                      </Button>
                      <Button size="sm" variant="outline" onClick={() => { send({ op: "confirm", cid: t.confirm!.cid, ok: false }); setTurns((ts) => ts.map((x) => (x.confirm?.cid === t.confirm?.cid ? { ...x, confirm: null } : x))); }}>
                        Don't
                      </Button>
                    </div>
                  )}
                  {t.pending ? (
                    <div className="flex items-center gap-2 text-[13px] text-muted-foreground">
                      <Loader2 className="size-3.5 animate-spin" />
                      {t.by === "lfm" ? "Thinking…" : "Working…"}
                    </div>
                  ) : (
                    <div className={cn("text-[13.5px] leading-relaxed whitespace-pre-wrap", t.error && "text-destructive")}>
                      {(typeof t.text === "string" ? t.text : String(t.text ?? "")).replace(/\*\*/g, "")}
                    </div>
                  )}
                  {!t.pending && t.by && (
                    <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground/70">
                      {t.by === "needle" ? <Zap className="size-3" /> : <Sparkles className="size-3" />}
                      {t.by === "needle" ? "Instant" : "Reasoned"}
                      {t.ms ? ` · ${(t.ms / 1000).toFixed(1)} s` : ""}
                      {t.device ? ` · ${t.device.toUpperCase()}` : ""}
                      <button className="ml-1 rounded p-0.5 hover:bg-accent hover:text-foreground" title="Read this answer aloud"
                        onClick={() => void send({ op: "speak", id: `p${Date.now()}`, text: t.text })}>
                        <Play className="size-3" />
                      </button>
                    </div>
                  )}
                </div>
              ),
            )}
            <div ref={end} />
          </div>
        )}
      </div>

      <div className="pt-2 pb-5 shrink-0">
        <div className="flex items-end gap-2 rounded-2xl border bg-card p-2 focus-within:border-foreground/20">
          <Textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                ask(text);
              }
            }}
            rows={1}
            placeholder="Ask Aether anything…"
            className="max-h-40 min-h-9 flex-1 resize-none border-0 bg-transparent text-[13.5px] shadow-none focus-visible:ring-0 dark:bg-transparent"
          />
          {!text.trim() && !busy ? (
            <Button size="icon" variant="ghost" className="size-8 rounded-full" onClick={() => setVoice(true)} aria-label="Talk to Aether" title="Talk to Aether">
              <AudioLines className="size-4" />
            </Button>
          ) : null}
          <Button size="icon" className="size-8 rounded-full" disabled={!text.trim() || busy} onClick={() => ask(text)} aria-label="Send">
            {busy ? <Loader2 className="size-4 animate-spin" /> : <ArrowUp className="size-4" />}
          </Button>
        </div>
      </div>
    </div>
  );
}
