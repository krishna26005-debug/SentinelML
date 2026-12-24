/** Original mark: two traces that run together, then diverge (observed vs. control). */
export function LogoMark({ size = 22, title = "SentinelML" }: { size?: number; title?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" role="img" aria-label={title}>
      <rect x="0.5" y="0.5" width="23" height="23" rx="6" fill="var(--panel-2)" stroke="var(--border-strong)" />
      <path d="M4 15.5 C 7 15.5, 8 12, 11 12 S 15 12.2, 20 6.5" fill="none" stroke="var(--accent)" strokeWidth="1.9" strokeLinecap="round" />
      <path d="M4 15.5 C 7 15.5, 8 12, 11 12 S 15 13.4, 20 17" fill="none" stroke="var(--control)" strokeWidth="1.9" strokeLinecap="round" strokeDasharray="2.2 2.2" />
      <circle cx="11" cy="12" r="1.5" fill="var(--text)" />
    </svg>
  );
}
