"use client";

import { useState } from "react";
import { KeyRound } from "lucide-react";
import type { ModelToken } from "@/lib/data";
import { StatusChip } from "@/components/studio/status-chip";
import { EmptyState } from "@/components/studio/empty-state";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

const date = (iso: string | null) =>
  iso ? new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }) : "Never";

const HEAD = "px-4 py-2 text-left text-xs font-medium text-muted";
const CELL = "px-4 py-3 text-[15px] text-text";

export function TokenTable({
  tokens,
  onRevoke,
}: {
  tokens: ModelToken[];
  onRevoke: (id: string) => Promise<void> | void;
}) {
  const [target, setTarget] = useState<ModelToken | null>(null);
  const [busy, setBusy] = useState(false);

  async function confirm() {
    if (!target) return;
    setBusy(true);
    await onRevoke(target.id);
    setBusy(false);
    setTarget(null);
  }

  if (tokens.length === 0) {
    return <EmptyState icon={KeyRound} title="No model tokens yet" body="Create a token to use Zerolag models from your own tools." />;
  }

  return (
    <>
      <div role="table" aria-label="Model tokens" className="overflow-hidden rounded-card border border-border">
        <div role="rowgroup" className="hidden bg-surface-muted md:block">
          <div role="row" className="grid grid-cols-[1.2fr_1.4fr_1fr_1fr_1fr_auto]">
            <span role="columnheader" className={HEAD}>Name</span>
            <span role="columnheader" className={HEAD}>Token</span>
            <span role="columnheader" className={HEAD}>Created</span>
            <span role="columnheader" className={HEAD}>Last used</span>
            <span role="columnheader" className={HEAD}>Status</span>
            <span role="columnheader" className={`${HEAD} w-28`}>
              <span className="sr-only">Actions</span>
            </span>
          </div>
        </div>
        <div role="rowgroup">
          {tokens.map((t) => {
            const revoked = !!t.revoked_at;
            return (
              <div
                key={t.id}
                role="row"
                className="grid grid-cols-2 items-center gap-y-1 border-t border-border py-2 first:border-t-0 md:grid-cols-[1.2fr_1.4fr_1fr_1fr_1fr_auto] md:gap-y-0 md:py-0 md:first:border-t"
              >
                <span role="cell" className={`${CELL} font-medium`}>{t.name}</span>
                <span role="cell" className={`${CELL} font-mono text-[13px]`}>
                  {t.prefix}…
                </span>
                <span role="cell" className={`${CELL} text-[13px] text-muted md:text-[15px] md:text-text`}>
                  <span className="md:sr-only">Created </span>
                  {date(t.created_at)}
                </span>
                <span role="cell" className={`${CELL} text-[13px] text-muted md:text-[15px] md:text-text`}>
                  <span className="md:sr-only">Last used </span>
                  {date(t.last_used_at)}
                </span>
                <span role="cell" className={CELL}>
                  {revoked ? <StatusChip status="paused" label="Revoked" /> : <StatusChip status="active" />}
                </span>
                <span role="cell" className={`${CELL} md:w-28 md:text-right`}>
                  {revoked ? null : (
                    <Button variant="secondary" size="sm" aria-label={`Revoke ${t.name}`} onClick={() => setTarget(t)}>
                      Revoke
                    </Button>
                  )}
                </span>
              </div>
            );
          })}
        </div>
      </div>

      <Dialog open={!!target} onOpenChange={(o) => !o && setTarget(null)}>
        <DialogContent role="alertdialog" className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle className="text-xl font-semibold">Revoke this token?</DialogTitle>
            <DialogDescription>
              {target?.name} will stop working straight away. Anything using it will lose access. This cannot be undone.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setTarget(null)}>
              Cancel
            </Button>
            <Button variant="destructive" onClick={confirm} disabled={busy}>
              Revoke token
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
