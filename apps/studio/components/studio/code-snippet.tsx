"use client";

import { Copy } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";

export function CodeSnippet({
  code,
  language,
  label,
}: {
  code: string;
  language: string;
  label?: string;
}) {
  async function copy() {
    try {
      await navigator.clipboard.writeText(code);
      toast("Copied");
    } catch {
      toast("Could not copy");
    }
  }

  return (
    <div className="overflow-hidden rounded-card border border-border bg-surface-muted">
      <div className="flex items-center justify-between border-b border-border px-4 py-2">
        <span className="text-xs font-medium text-muted">{label ?? language}</span>
        <Button variant="tertiary" size="icon" className="size-8" aria-label="Copy code" onClick={copy}>
          <Copy aria-hidden="true" />
        </Button>
      </div>
      <pre className="overflow-x-auto p-4 font-mono text-[13px] leading-relaxed text-text" tabIndex={0}>
        <code data-language={language}>{code}</code>
      </pre>
    </div>
  );
}
