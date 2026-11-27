import { FileText } from "lucide-react";

/** A knowledge source a reply drew on. */
export function Citation({ source }: { source: string }) {
  return (
    <span className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-border bg-surface px-2.5 py-1 text-xs text-text">
      <FileText className="size-3.5 shrink-0 text-muted" aria-hidden="true" />
      <span className="truncate">{source}</span>
    </span>
  );
}
