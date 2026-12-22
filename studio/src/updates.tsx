import { invoke } from "@tauri-apps/api/core";
import { Download, ExternalLink, RefreshCw, RotateCw } from "lucide-react";
import { useEffect, useState } from "react";
import { Row, Section } from "@/components/setting";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import type { Settings } from "@/lib/aether";

/** Updates from GitHub Releases. The core checks, downloads, verifies and installs; this shows it. */
const inTauri = "__TAURI_INTERNALS__" in window;
type U = {
  current?: string; studio_version: string; state?: string; latest?: string; notes?: string; page?: string;
  size?: number; done?: number; error?: string; checked_at?: number; installable?: boolean; core_running?: boolean;
};

const mb = (n = 0) => `${Math.round(n / 1e6)} MB`;
function when(t?: number) {
  if (!t) return "never";
  const d = Date.now() / 1000 - t;
  if (d < 90) return "just now";
  if (d < 3600) return `${Math.round(d / 60)} minutes ago`;
  if (d < 86400) return `${Math.round(d / 3600)} hours ago`;
  return new Date(t * 1000).toLocaleDateString();
}

export function UpdatesSection({ s, set }: { s: Settings; set: (p: Partial<Settings>) => void }) {
  const [u, setU] = useState<U>({ studio_version: "0.1.0", state: "none" });
  const [err, setErr] = useState("");
  const [restarting, setRestarting] = useState(false);

  useEffect(() => {
    if (!inTauri) return;
    let live = true;
    const poll = () => void invoke<U>("update_status").then((v) => live && setU(v));
    poll();
    const busy = ["checking", "downloading", "installing"].includes(u.state ?? "");
    const t = window.setInterval(poll, busy || restarting ? 700 : 5000);
    return () => { live = false; window.clearInterval(t); };
  }, [u.state, restarting]);

  const run = async (op: string) => {
    setErr("");
    try {
      await invoke("update_command", { op });
      if (op === "update_install") setRestarting(true);
      setU((x) => ({ ...x, state: op === "update_check" ? "checking" : op === "update_download" ? "downloading" : "installing" }));
    } catch (e) {
      setErr(String(e));
    }
  };

  const version = u.current || u.studio_version;
  const state = u.state ?? "none";
  const pct = u.size ? Math.min(100, Math.round(((u.done ?? 0) / u.size) * 100)) : 0;
  let line = `Last checked ${when(u.checked_at)}.`;
  if (state === "none") line = u.checked_at ? `You're up to date. Checked ${when(u.checked_at)}.` : "Not checked yet.";
  if (state === "checking") line = "Checking…";
  if (state === "available") line = `Aether ${u.latest} is available${u.size ? ` (${mb(u.size)})` : ""}.`;
  if (state === "downloading") line = `Downloading Aether ${u.latest}… ${pct}% of ${mb(u.size)}`;
  if (state === "ready") line = `Aether ${u.latest} is downloaded and checked. Restart to finish.`;
  if (state === "installing" || restarting) line = `Installing Aether ${u.latest}. Aether and Studio will restart…`;
  if (state === "error") line = u.error || "The last update attempt failed.";

  return (
    <Section title="Updates" description="New versions come from Aether's GitHub releases. Every download is checked against its published checksum before anything is replaced.">
      <Row label={`Aether ${version}`} description={<span className={state === "error" ? "text-destructive" : undefined}>{err || line}</span>}>
        {state === "available" && (
          <Button size="sm" onClick={() => void run(u.installable ? "update_download" : "update_check")} disabled={!u.installable}>
            <Download className="size-3.5" /> Download
          </Button>
        )}
        {state === "ready" && (
          <Button size="sm" onClick={() => void run("update_install")} disabled={restarting}>
            <RotateCw className="size-3.5" /> Restart and update
          </Button>
        )}
        {state === "error" && u.latest && u.installable && (
          <Button size="sm" variant="outline" onClick={() => void run("update_download")}>Try again</Button>
        )}
        <Button size="sm" variant="outline" onClick={() => void run("update_check")} disabled={["checking", "downloading", "installing"].includes(state) || restarting}>
          <RefreshCw className={`size-3.5${state === "checking" ? " animate-spin" : ""}`} /> Check now
        </Button>
      </Row>
      {state === "downloading" && (
        <div className="px-4 py-3">
          <div className="h-1.5 overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-primary transition-[width]" style={{ width: `${pct}%` }} /></div>
        </div>
      )}
      {(state === "available" || state === "ready" || state === "downloading") && u.notes && (
        <div className="space-y-2 px-4 py-3">
          <p className="text-[12.5px] font-medium">What's new in {u.latest}</p>
          <p className="max-h-40 overflow-auto whitespace-pre-wrap text-[12.5px] leading-relaxed text-muted-foreground">{u.notes.replace(/\r/g, "").trim()}</p>
          {u.page && (
            <a className="inline-flex items-center gap-1 text-[12.5px] text-primary hover:underline" href={u.page} target="_blank" rel="noreferrer">
              Release page <ExternalLink className="size-3" />
            </a>
          )}
        </div>
      )}
      {u.installable === false && (
        <Row label="Development build" description="This copy runs from a source checkout, so it checks for updates but doesn't install them. Pull and rebuild instead." />
      )}
      {u.core_running === false && <Row label="Aether isn't running" description="Updates are checked and installed by Aether itself. Start it to check." />}
      <Row label="Check for updates automatically" description="Once a day, in the background.">
        <Switch checked={s.check_updates !== false} onCheckedChange={(v) => set({ check_updates: v })} />
      </Row>
      <Row label="Download updates automatically" description="Installing still waits for you to choose Restart and update.">
        <Switch checked={s.auto_update_download !== false} disabled={s.check_updates === false} onCheckedChange={(v) => set({ auto_update_download: v })} />
      </Row>
    </Section>
  );
}
