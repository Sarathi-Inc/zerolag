"use client";

import { useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  HAND_OVER,
  handOver,
  handoverBody,
  handoverItems,
  receiverOptions,
  type HandoverCandidates,
  type Organisation,
} from "@/lib/organisation";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

const SELECT =
  "h-10 w-full rounded-input border border-input bg-surface px-2 text-[14px] text-text focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none";

/** Hand a member's or former member's shared agents, AI employees and skills to a colleague.
 *  Everything starts ticked. `skipLabel`/`onSkip` add a way on without handing over (the remove flow). */
export function HandoverDialog({
  open,
  onOpenChange,
  org,
  giver,
  candidates,
  onDone,
  skipLabel,
  onSkip,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  org: Organisation;
  giver: { user_id: string; email: string };
  candidates: HandoverCandidates;
  onDone: () => void | Promise<void>;
  skipLabel?: string;
  onSkip?: () => void;
}) {
  const items = handoverItems(candidates);
  const receivers = receiverOptions(org, giver.user_id);
  const [chosen, setChosen] = useState<Set<string>>(() => new Set(items.map((i) => i.key)));
  const [to, setTo] = useState("");
  const [busy, setBusy] = useState(false);

  function toggle(key: string, on: boolean) {
    setChosen((s) => {
      const n = new Set(s);
      if (on) n.add(key);
      else n.delete(key);
      return n;
    });
  }

  async function submit() {
    if (busy || !to || chosen.size === 0) return;
    setBusy(true);
    try {
      const r = await handOver(giver.user_id, handoverBody(items, chosen, to));
      toast(r.message);
      onOpenChange(false);
      await onDone();
    } catch (e) {
      toast(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="text-xl font-semibold">Hand over {giver.email}&apos;s things?</DialogTitle>
          <DialogDescription>
            These are shared with your organisation. The colleague you choose owns them from now on and pays for their use.
            Their conversations, memory, approvals and app connections stay with {giver.email}.
          </DialogDescription>
        </DialogHeader>
        <ul aria-label="What to hand over" className="flex max-h-72 flex-col gap-2 overflow-y-auto">
          {items.map((i) => (
            <li key={i.key}>
              <label className="flex items-start gap-3 rounded-card border border-border bg-surface px-3 py-2">
                <Checkbox
                  className="mt-1"
                  checked={chosen.has(i.key)}
                  onCheckedChange={(v) => toggle(i.key, v === true)}
                  aria-label={`Hand over ${i.label}`}
                />
                <span className="flex min-w-0 flex-col">
                  <span className="truncate text-[15px] text-text">{i.label}</span>
                  <span className="text-[13px] text-muted">
                    {i.kind}
                    {i.detail ? ` · ${i.detail}` : ""}
                  </span>
                </span>
              </label>
            </li>
          ))}
        </ul>
        <label className="flex flex-col gap-1.5 text-[13px] text-muted">
          Hand over to
          <select aria-label="Hand over to" className={SELECT} value={to} disabled={busy} onChange={(e) => setTo(e.target.value)}>
            <option value="">Choose a colleague</option>
            {receivers.map((m) => (
              <option key={m.user_id} value={m.user_id}>
                {m.email}
              </option>
            ))}
          </select>
        </label>
        <DialogFooter>
          {onSkip ? (
            <Button variant="secondary" disabled={busy} onClick={onSkip}>
              {skipLabel ?? "Skip"}
            </Button>
          ) : (
            <Button variant="secondary" disabled={busy} onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
          )}
          <Button disabled={busy || !to || chosen.size === 0} onClick={() => void submit()}>
            {HAND_OVER}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
