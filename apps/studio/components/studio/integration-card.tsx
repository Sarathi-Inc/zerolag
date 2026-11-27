"use client";

import { useState } from "react";
import {
  CreditCard,
  Database,
  FileText,
  HardDrive,
  Mail,
  MessageSquare,
  Plug,
  ShoppingBag,
  Users,
  Webhook,
  type LucideIcon,
} from "lucide-react";
import type { Integration } from "@/lib/data";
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

// Lucide stand-ins: no brand logos in the prototype.
const ICONS: Record<string, LucideIcon> = {
  "int-gmail": Mail,
  "int-slack": MessageSquare,
  "int-shopify": ShoppingBag,
  "int-notion": FileText,
  "int-postgres": Database,
  "int-webhook": Webhook,
  "int-mcp": Plug,
  "int-drive": HardDrive,
  "int-hubspot": Users,
  "int-stripe": CreditCard,
};

export function IntegrationCard({
  integration,
  onConnect,
}: {
  integration: Integration;
  onConnect: (id: string) => Promise<void> | void;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const Icon = ICONS[integration.id] ?? Plug;

  async function authorize() {
    setBusy(true);
    await onConnect(integration.id);
    setBusy(false);
    setOpen(false);
  }

  return (
    <li className="flex flex-col gap-3 rounded-card border border-border bg-surface p-4">
      <div className="flex items-start justify-between gap-2">
        <span className="flex size-9 items-center justify-center rounded-input bg-primary-soft text-primary">
          <Icon className="size-[18px]" aria-hidden="true" />
        </span>
        {integration.connected ? <StatusChip status="connected" /> : null}
      </div>
      <div>
        <h3 className="text-[15px] font-semibold text-text">{integration.name}</h3>
        <p className="mt-0.5 text-[13px] text-muted">{integration.description}</p>
      </div>
      <div className="mt-auto">
        {integration.connected ? null : (
          <Button variant="secondary" size="sm" onClick={() => setOpen(true)}>
            Connect
            <span className="sr-only"> {integration.name}</span>
          </Button>
        )}
      </div>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle className="text-xl font-semibold">Connect {integration.name}</DialogTitle>
            <DialogDescription>
              {integration.description} Your agents can use {integration.name} only after you add it to an agent in
              its Tools tab, and you review the permissions there.
            </DialogDescription>
          </DialogHeader>
          <ul className="list-disc space-y-1 pl-5 text-[13px] text-muted">
            <li>zerolag stores the credential securely and never shows it again.</li>
            <li>You can disconnect at any time.</li>
          </ul>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button onClick={authorize} disabled={busy}>
              Authorize
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </li>
  );
}
