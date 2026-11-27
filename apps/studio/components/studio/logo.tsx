import { cn } from "@/lib/utils";

export function LogoMark({ className }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.2"
      strokeLinecap="round"
      aria-hidden="true"
      className={cn("size-6 shrink-0 text-primary", className)}
    >
      <path d="M12 2.5v6.2M12 15.3v6.2M2.5 12h6.2M15.3 12h6.2M5.3 5.3l4.4 4.4M14.3 14.3l4.4 4.4M18.7 5.3l-4.4 4.4M9.7 14.3l-4.4 4.4" />
    </svg>
  );
}

export function Logo({
  collapsed = false,
  stacked = false,
  tag = true,
  className,
}: {
  collapsed?: boolean;
  /** Put the Prototype tag under the name (for narrow spaces like the sidebar). */
  stacked?: boolean;
  /** Show the Prototype tag. The public landing page turns it off. */
  tag?: boolean;
  className?: string;
}) {
  return (
    <span className={cn("inline-flex items-center gap-2.5", className)}>
      <LogoMark />
      {collapsed ? (
        <span className="sr-only">zerolag Agent Studio</span>
      ) : (
        <span className={cn("flex gap-2", stacked ? "flex-col items-start gap-0.5 leading-none" : "items-center")}>
          <span className="text-[15px] font-semibold tracking-tight whitespace-nowrap text-text">zerolag Agent Studio</span>
          {tag ? (
          <span className="rounded-full border border-primary/30 bg-surface px-2 py-0.5 text-xs leading-none font-medium text-primary-ink">
            Prototype
          </span>
          ) : null}
        </span>
      )}
    </span>
  );
}
