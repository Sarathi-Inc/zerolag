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
        <span className="sr-only">Zerolag Agent Studio</span>
      ) : (
        <span className={cn("text-[15px] font-semibold tracking-tight whitespace-nowrap text-text", stacked && "leading-none")}>
          Zerolag Agent Studio
        </span>
      )}
    </span>
  );
}
