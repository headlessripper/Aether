import { Plus, X } from "lucide-react";
import { invoke } from "@tauri-apps/api/core";
import { useEffect, useState } from "react";
import { Row, Section } from "@/components/setting";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import type { Settings } from "@/lib/aether";

/** Dictation: how spoken words become text in other apps, and the names Aether should know. */

type Word = { term: string; context?: string[]; heard_as?: string[] };
const inTauri = "__TAURI_INTERNALS__" in window;

export function DictationSettings({ s, set }: { s: Settings; set: (p: Partial<Settings>) => void }) {
  const [words, setWords] = useState<Word[]>([]);
  const [draft, setDraft] = useState("");
  const [gpu, setGpu] = useState(false);
  useEffect(() => {
    if (!inTauri) return;
    void invoke<Word[]>("get_words").then((w) => setWords(Array.isArray(w) ? w : []));
    void invoke<boolean>("second_pass_ready").then(setGpu);
  }, []);
  const save = (next: Word[]) => {
    setWords(next);
    if (inTauri) void invoke("save_words", { words: next });
  };
  const add = () => {
    const term = draft.trim();
    if (!term || words.some((w) => w.term.toLowerCase() === term.toLowerCase())) return setDraft("");
    save([...words, { term, context: [], heard_as: [] }]);
    setDraft("");
  };

  return (
    <Section title="Dictation" description="Say “take dictation” in voice mode, or use the Dictate shortcut, and Aether types into the app you're in. Edit by voice: “delete that”, “replace Pria with Priya”, “delete the last sentence”, “make that more formal”.">
      <Row label="Style" description={s.dictation_style === "faithful" ? "Types exactly what you said, including “um” and repeated words." : "Leaves out “um”, “uh” and repeated words. Never changes a word you meant."}>
        <Select value={s.dictation_style ?? "clean"} onValueChange={(v) => set({ dictation_style: v as "clean" | "faithful" })}>
          <SelectTrigger className="w-40"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="clean">Clean</SelectItem>
            <SelectItem value="faithful">Exactly as said</SelectItem>
          </SelectContent>
        </Select>
      </Row>
      <Row label="Double-check on the GPU"
        description={gpu ? "Whisper rechecks each sentence a moment after it's typed and corrects names and technical words in place. Uses about 1 GB of graphics memory."
          : "Needs an NVIDIA GPU and the Whisper model (1.5 GB)."}>
        <Switch checked={gpu && (s.dictation_second_pass ?? true)} disabled={!gpu} onCheckedChange={(v) => set({ dictation_second_pass: v })} />
      </Row>
      <div className="space-y-3 px-4 py-3">
        <div>
          <div className="text-[13.5px] text-foreground">Your words</div>
          <p className="mt-0.5 text-[12.5px] text-muted-foreground">Names and terms Aether should spell your way. Words you correct by voice are added here.</p>
        </div>
        {words.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {words.map((w) => (
              <span key={w.term} className="group inline-flex items-center gap-1 rounded-full border bg-background py-0.5 pl-2.5 pr-1 text-[12.5px]"
                title={w.heard_as?.length ? `Fixes: ${w.heard_as.join(", ")}` : undefined}>
                {w.term}
                {!!w.heard_as?.length && <span className="text-[11px] text-muted-foreground">· {w.heard_as.length} fix{w.heard_as.length === 1 ? "" : "es"}</span>}
                <button aria-label={`Remove ${w.term}`} className="rounded-full p-0.5 text-muted-foreground hover:bg-accent hover:text-foreground"
                  onClick={() => save(words.filter((x) => x.term !== w.term))}>
                  <X className="size-3" />
                </button>
              </span>
            ))}
          </div>
        )}
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); add(); }}>
          <Input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Add a name or term, e.g. Siobhan" className="h-8 max-w-xs text-[13px]" />
          <Button type="submit" variant="outline" size="sm" className="gap-1" disabled={!draft.trim()}><Plus className="size-3.5" /> Add</Button>
        </form>
      </div>
    </Section>
  );
}
