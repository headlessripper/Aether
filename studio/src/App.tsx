import { getCurrentWindow } from "@tauri-apps/api/window";
import { Bot, Gauge, Info, Minus, ScanText, Settings2, Square, X, AudioLines, MessageSquare } from "lucide-react";
import { useState, type ComponentType } from "react";
import { Mark } from "@/components/mark";
import { ScrollArea } from "@/components/ui/scroll-area";
import { TooltipProvider } from "@/components/ui/tooltip";
import { useSettings } from "@/lib/aether";
import { cn } from "@/lib/utils";
import { AssistantPage } from "@/assistant";
import { AboutPage, AgentsPage, GeneralPage, PerformancePage, ReadingPage, VoicePage } from "@/pages";
import { invoke } from "@tauri-apps/api/core";
import { Onboarding } from "@/onboarding";

type PageId = "assistant" | "general" | "voice" | "reading" | "performance" | "agents" | "about";

const NAV: { id: PageId; label: string; icon: ComponentType<{ className?: string }> }[] = [
  { id: "assistant", label: "Assistant", icon: MessageSquare },
  { id: "general", label: "General", icon: Settings2 },
  { id: "voice", label: "Voice", icon: AudioLines },
  { id: "reading", label: "Reading", icon: ScanText },
  { id: "performance", label: "Performance", icon: Gauge },
  { id: "agents", label: "Agents", icon: Bot },
];

const inTauri = "__TAURI_INTERNALS__" in window;

function TitleBar({ saved }: { saved: string }) {
  const win = inTauri ? getCurrentWindow() : null;
  return (
    <div data-tauri-drag-region className="flex h-10 shrink-0 items-center justify-end gap-3 pl-4">
      <span data-tauri-drag-region className="mr-auto" />
      <span className={cn("text-[12px] text-muted-foreground transition-opacity", saved === "idle" ? "opacity-0" : "opacity-100")}>
        {saved === "saving" ? "Saving…" : saved === "offline" ? "Saved · Aether isn't running" : "Saved"}
      </span>
      <div className="flex h-full">
        <button aria-label="Minimize" onClick={() => win?.minimize()} className="grid h-full w-11 place-items-center text-muted-foreground hover:bg-white/5 hover:text-foreground">
          <Minus className="size-4" strokeWidth={1.5} />
        </button>
        <button aria-label="Maximize" onClick={() => win?.toggleMaximize()} className="grid h-full w-11 place-items-center text-muted-foreground hover:bg-white/5 hover:text-foreground">
          <Square className="size-3" strokeWidth={1.5} />
        </button>
        <button aria-label="Close" onClick={() => win?.close()} className="grid h-full w-11 place-items-center text-muted-foreground hover:bg-[#c42b1c] hover:text-white">
          <X className="size-4" strokeWidth={1.5} />
        </button>
      </div>
    </div>
  );
}

export default function App() {
  const [page, setPage] = useState<PageId>("assistant");
  const { settings, update, saved } = useSettings();
  const [onboarding, setOnboarding] = useState<boolean | null>(null);
  if (settings && onboarding === null) setOnboarding(!settings.onboarded || new URLSearchParams(location.search).has("onboarding"));

  if (settings && onboarding) {
    return (
      <TooltipProvider>
        <main className="flex h-full flex-col bg-background/80 text-[13.5px]">
          <TitleBar saved="idle" />
          <div className="min-h-0 flex-1">
            <Onboarding s={settings} set={update} onDone={(go) => {
              setOnboarding(false);
              setPage("assistant");
              if (go === "voice" && inTauri) void invoke("show_voice");
            }} />
          </div>
        </main>
      </TooltipProvider>
    );
  }

  return (
    <TooltipProvider>
      <div className="flex h-full text-[13.5px]">
        {/* Sidebar sits directly on Mica. */}
        <aside data-tauri-drag-region className="flex w-60 shrink-0 flex-col px-3 pt-3 pb-3">
          <div data-tauri-drag-region className="mb-6 flex items-center gap-2.5 px-2 pt-1">
            <Mark className="size-5 text-foreground" />
            <span data-tauri-drag-region className="text-[14px] font-semibold tracking-tight">
              Aether
            </span>
            <span className="text-[12px] text-muted-foreground">Studio</span>
          </div>
          <nav className="flex flex-col gap-0.5">
            {NAV.map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                onClick={() => setPage(id)}
                className={cn(
                  "flex h-9 items-center gap-3 rounded-md px-2.5 text-left text-[13.5px] transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/40",
                  page === id ? "bg-white/[0.07] text-foreground" : "text-muted-foreground hover:bg-white/[0.04] hover:text-foreground",
                )}
              >
                <Icon className="size-4" />
                {label}
              </button>
            ))}
          </nav>
          <div className="mt-auto">
            <button
              onClick={() => setPage("about")}
              className={cn(
                "flex h-9 w-full items-center gap-3 rounded-md px-2.5 text-[13.5px] transition-colors",
                page === "about" ? "bg-white/[0.07] text-foreground" : "text-muted-foreground hover:bg-white/[0.04] hover:text-foreground",
              )}
            >
              <Info className="size-4" />
              About
            </button>
          </div>
        </aside>

        {/* Content on a solid-ish surface for comfortable reading. */}
        <main className="flex min-w-0 flex-1 flex-col rounded-tl-xl border-t border-l bg-background/80">
          <TitleBar saved={saved} />
          {page === "assistant" ? (
            <div className="mx-auto flex w-full max-w-[720px] min-h-0 flex-1 flex-col px-10 pt-2 pb-0">
              <AssistantPage />
            </div>
          ) : (
            <ScrollArea className="min-h-0 flex-1">
              <div className="mx-auto max-w-[720px] px-10 pt-2 pb-16">
                {!settings ? null : page === "general" ? (
                  <GeneralPage s={settings} set={update} />
                ) : page === "voice" ? (
                  <VoicePage s={settings} set={update} />
                ) : page === "reading" ? (
                  <ReadingPage s={settings} set={update} />
                ) : page === "performance" ? (
                  <PerformancePage s={settings} set={update} />
                ) : page === "agents" ? (
                  <AgentsPage s={settings} set={update} />
                ) : (
                  <AboutPage s={settings} set={update} />
                )}
              </div>
            </ScrollArea>
          )}
        </main>
      </div>
    </TooltipProvider>
  );
}
