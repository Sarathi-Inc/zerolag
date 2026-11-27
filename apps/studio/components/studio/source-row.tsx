"use client";

import { useState } from "react";
import { FileText, Globe, MoreHorizontal, Plug, RefreshCw, Trash2, type LucideIcon } from "lucide-react";
import type { KnowledgeSource, SourceKind } from "@/lib/data";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

const ICONS: Record<SourceKind, LucideIcon> = { file: FileText, website: Globe, connected: Plug };

export function SourceRow({
  source,
  onResync,
  onRemove,
}: {
  source: KnowledgeSource;
  onResync: (id: string) => Promise<void> | void;
  onRemove: (id: string) => Promise<void> | void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const Icon = ICONS[source.kind];

  async function remove() {
    setBusy(true);
    await onRemove(source.id);
    setBusy(false);
    setConfirming(false);
  }

  return (
    <li className="flex items-center gap-3 p-4">
      <span className="flex size-10 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary">
        <Icon className="size-5" aria-hidden="true" />
      </span>
      <div className="min-w-0 flex-1">
        <p data-source-name className="truncate text-[15px] font-semibold text-text">
          {source.name}
        </p>
        <p className="truncate text-[13px] text-muted">{source.detail}</p>
      </div>
      <StatusChip status={source.status} className="shrink-0" />
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="tertiary" size="icon" className="shrink-0" aria-label={`Actions for ${source.name}`}>
            <MoreHorizontal aria-hidden="true" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => onResync(source.id)}>
            <RefreshCw aria-hidden="true" /> Re-sync
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => setConfirming(true)}>
            <Trash2 aria-hidden="true" /> Remove
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <Dialog open={confirming} onOpenChange={setConfirming}>
        <DialogContent role="alertdialog" className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle className="text-xl font-semibold">Remove this source?</DialogTitle>
            <DialogDescription className="break-all">
              The agent will stop using {source.name} to answer questions. You can add it again later.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setConfirming(false)}>
              Cancel
            </Button>
            <Button variant="destructive" onClick={remove} disabled={busy}>
              Remove source
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </li>
  );
}
