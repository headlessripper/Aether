import { FolderOpen, Mic, RotateCcw, SkipForward, Square } from "lucide-react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useCallback, useEffect, useRef, useState } from "react";
import { Row, Section } from "@/components/setting";
import { Button } from "@/components/ui/button";
import { openFolder } from "@/lib/aether";
import { cn } from "@/lib/utils";

/**
 * Test speech recognition with your own voice: read sentences aloud, then see what Aether heard.
 * The recordings (16 kHz, as voice mode hears them) stay on this PC, in the format the STT
 * benchmark reads, so recognisers can be compared on real speech instead of synthetic speech.
 */

type Item = { text: string; noise: boolean };
type Result = { said: string; heard: string; errors: number; noisy: boolean };
type Score = { wer: number; n: number };
type Phase = "idle" | "loading" | "ready" | "recording" | "done" | "checking" | "checked" | "enrolled";

const inTauri = "__TAURI_INTERNALS__" in window;
const send = (msg: Record<string, unknown>) => (inTauri ? invoke("recorder_send", { msg }) : Promise.resolve());

/** mode "test": score recognition on your voice. mode "enroll": record your voiceprint. */
export function SpeechTest({ mode = "test", onEnrolled, onCancel, autoStart = false }: { mode?: "test" | "enroll"; onEnrolled?: () => void; onCancel?: () => void; autoStart?: boolean }) {
  const enrolling = mode === "enroll";
  const [phase, setPhase] = useState<Phase>("idle");
  const [items, setItems] = useState<Item[]>([]);
  const [index, setIndex] = useState(0);
  const [saved, setSaved] = useState<Set<number>>(new Set());
  const [level, setLevel] = useState(0);
  const [warning, setWarning] = useState("");
  const [device, setDevice] = useState("");
  const [progress, setProgress] = useState("");
  const [results, setResults] = useState<{ items: Result[]; quiet?: Score; noisy?: Score } | null>(null);
  const onEnrolledRef = useRef(onEnrolled);
  onEnrolledRef.current = onEnrolled;
  const phaseRef = useRef(phase);
  phaseRef.current = phase;
  const indexRef = useRef(index);
  indexRef.current = index;
  const itemsRef = useRef(items);
  itemsRef.current = items;

  useEffect(() => {
    if (!inTauri) return;
    const un = listen<Record<string, any>>("recorder", ({ payload: e }) => {
      if (phaseRef.current === "idle") return; // the other recorder screen's session
      switch (e.ev) {
        case "sentences":
          setItems(e.items);
          setPhase("ready");
          break;
        case "open":
          setDevice(e.device);
          break;
        case "level":
          setLevel(Math.min(1, Math.sqrt(e.rms) * 3));
          break;
        case "saved": {
          setSaved((s) => new Set(s).add(e.index));
          setWarning(e.clipped ? "That was too loud and distorted. Move back a little and record it again."
            : e.quiet ? "That was very quiet. Move closer to the microphone, or check it's the right one."
            : "");
          const next = e.index + 1;
          if (next >= itemsRef.current.length) setPhase("done");
          else {
            setIndex(next);
            setPhase("ready");
          }
          break;
        }
        case "too_short":
          setWarning("Nothing was recorded. Press Record, read the sentence, then press Stop.");
          setPhase("ready");
          break;
        case "checking":
          setProgress(`${e.done + 1} of ${e.total}`);
          break;
        case "checked":
          setResults({ items: e.items, quiet: e.quiet, noisy: e.noisy });
          setPhase("checked");
          break;
        case "enrolled":
          setPhase("enrolled");
          onEnrolledRef.current?.();
          break;
        case "error":
          setWarning(e.text);
          if (phaseRef.current === "recording" || phaseRef.current === "loading") setPhase("ready");
          if (phaseRef.current === "checking") setPhase("done");
          break;
        case "exited":
          if (phaseRef.current !== "checked" && phaseRef.current !== "enrolled") setWarning("The recorder stopped unexpectedly.");
          break;
      }
    });
    return () => {
      void un.then((f) => f());
      void send({ op: "quit" });
    };
  }, []);

  const begin = () => {
    setPhase("loading");
    setIndex(0);
    setSaved(new Set());
    setResults(null);
    setWarning("");
    void send({ op: enrolling ? "enroll_begin" : "sentences" });
  };
  useEffect(() => { if (autoStart) begin(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const record = useCallback(() => {
    const it = itemsRef.current[indexRef.current];
    if (!it) return;
    setWarning("");
    setPhase("recording");
    void send({ op: "start", index: indexRef.current, text: it.text, noise: it.noise });
  }, []);
  const stop = useCallback(() => void send({ op: "stop" }), []);
  const skip = () => {
    void send({ op: "cancel" });
    if (index + 1 >= items.length) setPhase("done");
    else {
      setIndex(index + 1);
      setPhase("ready");
    }
  };
  const check = () => {
    setPhase("checking");
    setProgress("");
    void send({ op: enrolling ? "enroll_finish" : "check" });
  };
  const close = () => {
    void send({ op: "quit" });
    setPhase("idle");
    onCancel?.();
  };

  // Space starts and stops recording, so you can keep your eyes on the sentence.
  useEffect(() => {
    if (phase !== "ready" && phase !== "recording") return;
    const onKey = (e: KeyboardEvent) => {
      if (e.code !== "Space" || e.repeat || (e.target as HTMLElement)?.closest("input, textarea, button")) return;
      e.preventDefault();
      if (phaseRef.current === "ready") record();
      else if (phaseRef.current === "recording") stop();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [phase, record, stop]);

  if (phase === "idle" && enrolling) return null;
  if (phase === "enrolled") {
    return (
      <Section title="Your voice">
        <Row label="Aether knows your voice now" description="Turn on “Respond only to my voice” below to ignore other people and videos." >
          <Button variant="ghost" size="sm" onClick={close}>Done</Button>
        </Row>
      </Section>
    );
  }
  if (phase === "idle") {
    return (
      <Section title="Test speech recognition" description="How well Aether understands you, measured on your own voice and microphone.">
        <Row label="Read 20 short sentences aloud" description="About five minutes. The last five are read with music or a video playing. Recordings stay on this PC.">
          <Button variant="outline" size="sm" onClick={begin} disabled={!inTauri}>Start</Button>
        </Row>
      </Section>
    );
  }

  const item = items[index];
  const total = items.length;
  return (
    <Section title={enrolling ? "Teach Aether your voice" : "Test speech recognition"} description={device ? `Microphone: ${device}` : "Opening the microphone…"}>
      {(phase === "loading" || phase === "ready" || phase === "recording") && item && (
        <div className="space-y-5 p-5">
          <div className="flex items-center justify-between text-[12px] text-muted-foreground">
            <span className="tabular-nums">Sentence {index + 1} of {total}</span>
            {item.noise && <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-amber-600 dark:text-amber-400">Play music or a video in the background</span>}
          </div>
          <p className="min-h-[3.5rem] text-[19px] font-medium leading-snug tracking-[-0.005em] text-foreground">{item.text}</p>
          <div className="h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden>
            <div className={cn("h-full rounded-full transition-[width] duration-75", phase === "recording" ? "bg-red-500" : "bg-muted-foreground/40")} style={{ width: `${Math.round(level * 100)}%` }} />
          </div>
          {warning && <p className="text-[12.5px] text-amber-600 dark:text-amber-400">{warning}</p>}
          <div className="flex items-center gap-2">
            {phase === "recording" ? (
              <Button onClick={stop} className="gap-2"><Square className="size-3.5 fill-current" /> Stop</Button>
            ) : (
              <Button onClick={record} disabled={phase === "loading"} className="gap-2"><Mic className="size-4" /> {saved.has(index) ? "Record again" : "Record"}</Button>
            )}
            <span className="ml-1 text-[12px] text-muted-foreground">or press Space</span>
            <div className="flex-1" />
            {index > 0 && phase !== "recording" && (
              <Button variant="ghost" size="sm" className="gap-1.5" onClick={() => setIndex(index - 1)}><RotateCcw className="size-3.5" /> Previous</Button>
            )}
            <Button variant="ghost" size="sm" className="gap-1.5" onClick={skip} disabled={phase === "recording"}><SkipForward className="size-3.5" /> Skip</Button>
            <Button variant="ghost" size="sm" onClick={close} disabled={phase === "recording"}>Cancel</Button>
          </div>
        </div>
      )}

      {(phase === "done" || phase === "checking") && (
        <Row label={`${saved.size} of ${total} sentences recorded`}
          description={phase === "checking" ? (enrolling ? "Learning your voice…" : `Listening to your recordings${progress ? ` · ${progress}` : "…"}`)
            : warning || (enrolling ? (saved.size >= 3 ? "Save your voiceprint. The recordings are deleted afterwards; only the voiceprint is kept." : "Record at least three sentences.") : "Now see what Aether heard.")}>
          <Button variant="ghost" size="sm" onClick={close}>{enrolling ? "Cancel" : "Close"}</Button>
          <Button size="sm" onClick={check} disabled={phase === "checking" || (enrolling ? saved.size < 3 : saved.size === 0)}>
            {phase === "checking" ? (enrolling ? "Saving…" : "Checking…") : enrolling ? "Save my voice" : "Check recognition"}
          </Button>
        </Row>
      )}

      {phase === "checked" && results && (
        <>
          <div className="grid grid-cols-2 divide-x divide-border">
            <Score label="Quiet room" score={results.quiet} />
            <Score label="With background noise" score={results.noisy} />
          </div>
          {results.items.filter((r) => r.errors).map((r, i) => (
            <div key={i} className="space-y-1 px-4 py-3 text-[13px]">
              <div className="text-muted-foreground"><span className="mr-2 text-[11px] uppercase tracking-wide">Said</span>{r.said}</div>
              <div className="text-foreground"><span className="mr-2 text-[11px] uppercase tracking-wide text-muted-foreground">Heard</span>{r.heard || "(nothing)"}</div>
            </div>
          ))}
          {results.items.every((r) => !r.errors) && <Row label="Every sentence was heard exactly." />}
          <Row label="Recordings" description="Kept on this PC to compare recognisers on your voice. Delete them any time.">
            <Button variant="ghost" size="sm" className="gap-1.5" onClick={() => void openFolder("recordings")}><FolderOpen className="size-3.5" /> Open folder</Button>
            <Button variant="outline" size="sm" onClick={begin}>Record again</Button>
            <Button variant="ghost" size="sm" onClick={close}>Done</Button>
          </Row>
        </>
      )}
    </Section>
  );
}

function Score({ label, score }: { label: string; score?: Score }) {
  const accuracy = score ? Math.max(0, 100 - score.wer) : null;
  return (
    <div className="px-4 py-4">
      <div className="text-[12px] text-muted-foreground">{label}</div>
      <div className="mt-1 text-[24px] font-semibold tabular-nums tracking-[-0.01em] text-foreground">
        {accuracy === null ? "—" : `${accuracy.toFixed(accuracy >= 99.95 ? 0 : 1)}%`}
      </div>
      <div className="text-[12px] text-muted-foreground">{score ? `words right · ${score.n} sentence${score.n === 1 ? "" : "s"}` : "not recorded"}</div>
    </div>
  );
}
