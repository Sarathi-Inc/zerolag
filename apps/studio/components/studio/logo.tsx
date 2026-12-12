import { cn } from "@/lib/utils";

/**
 * The Zerolag mark, the "proof ring": the zero of Zerolag closes with a check that breaks out of
 * the ring, a loop that ends in proof. Chittansh family colours: indigo ring, jade check.
 *
 * - `tile` (default): white ring and bright jade check on a deep-ink tile, the same as the favicon
 *   and app icon (`app/icon.svg`, `app/favicon.ico`, `app/apple-icon.png`). Reads in both themes.
 * - `bare`: no tile; indigo ring and jade check, lightened in the dark theme. For open layouts such
 *   as the landing page.
 */
export function LogoMark({ className, variant = "tile" }: { className?: string; variant?: "tile" | "bare" }) {
  const ring = variant === "tile" ? "text-white" : "text-primary dark:text-deep-accent";
  // The tile is the app icon: its colours are fixed so it matches `app/icon.svg` in both themes.
  const check = variant === "tile" ? "text-[#2fd3a2]" : "text-check";
  const mark = (
    <g transform="translate(-3 3)" fill="none" strokeLinecap="round" strokeLinejoin="round">
      <path className={ring} d="M65 24.02A30 30 0 1 0 78.98 57.76" stroke="currentColor" strokeWidth="14" />
      <path className={check} d="M44 48 56 60 88 22" stroke="currentColor" strokeWidth="12" />
    </g>
  );
  return (
    <svg viewBox="0 0 100 100" aria-hidden="true" className={cn("size-6 shrink-0", className)}>
      {variant === "tile" ? (
        <>
          <rect width="100" height="100" rx="26" fill="#0e1630" />
          <g transform="translate(50 50) scale(0.66) translate(-50.5 -53)">{mark}</g>
        </>
      ) : (
        mark
      )}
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
