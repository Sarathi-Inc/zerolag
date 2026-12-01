import { cn } from "@/lib/utils";

/**
 * The Zerolag mark: a slashed zero on a rounded tile. The slash runs past the ring toward the
 * top-right corner, a zero that is already moving. The tile takes `currentColor` (text-primary by
 * default); the glyph uses the primary foreground so it stays legible in both themes.
 */
export function LogoMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" aria-hidden="true" className={cn("size-6 shrink-0 text-primary-solid", className)}>
      <rect width="32" height="32" rx="9" fill="currentColor" />
      <path d="M0 9a9 9 0 0 1 9-9h14a9 9 0 0 1 9 9v3C22 8 10 8 0 13z" fill="white" opacity="0.14" />
      <g fill="none" stroke="var(--primary-foreground)" strokeLinecap="round">
        <ellipse cx="15" cy="17" rx="6" ry="7.75" strokeWidth="2.75" />
        <path d="M10.25 23.5 23.5 6.75" strokeWidth="2.75" />
      </g>
    </svg>
  );
}

export function Logo({
  collapsed = false,
  stacked = false,
  className,
}: {
  collapsed?: boolean;
  /** Narrow spaces like the sidebar: keep the name on its own line. */
  stacked?: boolean;
  className?: string;
}) {
  return (
    <span className={cn("inline-flex items-center gap-2.5", className)}>
      <LogoMark />
      {collapsed ? (
        <span className="sr-only">Zerolag</span>
      ) : (
        <span
          className={cn(
            "text-[16px] font-semibold tracking-[-0.025em] whitespace-nowrap text-text",
            stacked && "leading-none",
          )}
        >
          Zerolag
        </span>
      )}
    </span>
  );
}
