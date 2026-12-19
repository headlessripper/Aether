/** The Æ mark (brand direction B), drawn from the same 64-unit geometry as the tray icon. */
export function Mark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 64 64" className={className} fill="none" strokeWidth={6} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d="M8 54 28 10h26M28 10v44h26" stroke="currentColor" />
      <path d="M17 34h31" stroke="var(--brand)" />
    </svg>
  );
}
