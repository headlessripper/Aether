import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/** A titled group of settings rows on a quiet card. */
export function Section({ title, description, children, className }: { title: string; description?: string; children: ReactNode; className?: string }) {
  return (
    <section className={cn("space-y-3", className)}>
      <div className="px-1">
        <h2 className="text-[13px] font-medium text-foreground">{title}</h2>
        {description && <p className="mt-0.5 text-[12.5px] text-muted-foreground">{description}</p>}
      </div>
      <div className="divide-y divide-border overflow-hidden rounded-xl border bg-card">{children}</div>
    </section>
  );
}

/** One setting: label and description on the left, its control on the right. */
export function Row({ label, description, children, htmlFor }: { label: ReactNode; description?: ReactNode; children?: ReactNode; htmlFor?: string }) {
  return (
    <div className="flex min-h-14 items-center gap-6 px-4 py-3">
      <div className="min-w-0 flex-1">
        <label htmlFor={htmlFor} className="block text-[13.5px] leading-5 text-foreground">
          {label}
        </label>
        {description && <p className="mt-0.5 text-[12.5px] leading-[1.45] text-muted-foreground">{description}</p>}
      </div>
      {children && <div className="flex shrink-0 items-center gap-2">{children}</div>}
    </div>
  );
}

export function PageHeader({ title, description }: { title: string; description: string }) {
  return (
    <header className="mb-7">
      <h1 className="text-[22px] font-semibold tracking-[-0.01em] text-foreground">{title}</h1>
      <p className="mt-1 max-w-[56ch] text-[13.5px] text-muted-foreground">{description}</p>
    </header>
  );
}
