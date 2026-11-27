"use client";

import { useState } from "react";
import { RotateCcw } from "lucide-react";
import type { Version } from "@/lib/data";
import { relativeTime } from "@/components/studio/agent-row";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { Button } from "@/components/ui/button";

const SOURCE = { builder: "Builder", manual: "Manual edit", restore: "Restore" } as const;

export function VersionRow({ version, onRestore }: { version: Version; onRestore: (v: Version) => void }) {
  const [confirming, setConfirming] = useState(false);
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-3 p-4">
      <span className="flex h-10 min-w-10 shrink-0 items-center justify-center rounded-input bg-primary-soft px-2 font-mono text-[13px] font-medium text-text">
        {version.id}
      </span>
      <div className="min-w-0 flex-1 basis-56">
        <p className="text-[15px] text-text">
          {version.summary}
          {version.current ? (
            <span className="ml-2 rounded-full bg-surface-muted px-2 py-0.5 align-middle text-xs font-medium text-text">Current</span>
          ) : null}
        </p>
        <p className="text-[13px] text-muted">
          {version.author} · {SOURCE[version.source]} · {relativeTime(version.createdAt)}
        </p>
      </div>
      {version.current ? null : (
        <Button variant="secondary" size="sm" aria-label={`Restore ${version.id}`} onClick={() => setConfirming(true)}>
          <RotateCcw aria-hidden="true" /> Restore
        </Button>
      )}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={`Restore ${version.id}?`}
        description={`This creates a new version with the content of ${version.id}. Nothing is deleted, and you can go back at any time.`}
        confirmLabel="Restore version"
        onConfirm={() => onRestore(version)}
      />
    </li>
  );
}
