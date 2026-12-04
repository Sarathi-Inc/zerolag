"use client";

import { useId, useState } from "react";
import { CheckCircle2, ChevronDown } from "lucide-react";
import { cn } from "@/lib/utils";
import { approvalIdFromResult } from "@/lib/approvals";
import { ApprovalCard } from "./approvals/approval-card";

function Block({ label, text }: { label: string; text: string }) {
  return (
    <div>
      <p className="text-xs font-medium text-muted">{label}</p>
      <pre className="mt-1 overflow-x-auto rounded-input bg-surface-muted p-3 font-mono text-xs leading-5 whitespace-pre-wrap break-words text-text">
        {text}
      </pre>
    </div>
  );
}

/** One tool call in a reply. Collapsed by default; expands to the input and output. */
export function ToolExecution({
  name,
  subject,
  input,
  output,
}: {
  name: string;
  /** what it ran on, e.g. the document searched */
  subject: string;
  input: string;
  output: string;
}) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const approvalId = approvalIdFromResult(output);
  if (approvalId) return <ApprovalCard id={approvalId} compact />;
  return (
    <div className="rounded-card border border-border bg-surface">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-3 rounded-card px-4 py-3 text-left focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
      >
        <CheckCircle2 className="size-4 shrink-0 text-success" aria-hidden="true" />
        <span className="min-w-0 flex-1 text-[13px] leading-5 text-text">
          <span className="block truncate">Tool: {name === "knowledge" ? "Knowledge search" : name}</span>
          <span className="block truncate text-muted">{subject}</span>
        </span>
        <ChevronDown
          className={cn("size-4 shrink-0 text-muted transition-transform duration-150", open && "rotate-180")}
          aria-hidden="true"
        />
      </button>
      {open ? (
        <div id={panelId} className="flex flex-col gap-3 border-t border-border px-4 py-3">
          <Block label="Input" text={JSON.stringify({ query: input }, null, 2)} />
          <Block label="Output" text={JSON.stringify({ result: output }, null, 2)} />
        </div>
      ) : null}
    </div>
  );
}
