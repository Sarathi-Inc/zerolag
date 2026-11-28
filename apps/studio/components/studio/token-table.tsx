"use client";

import { useState } from "react";
import { KeyRound } from "lucide-react";
import type { ModelToken } from "@/lib/data";
import { relativeTime } from "@/components/studio/agent-row";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { EmptyState } from "@/components/studio/empty-state";
import { Button } from "@/components/ui/button";

const date = (iso: string) => new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });

const HEAD = "px-4 py-2 text-left text-xs font-medium text-muted";
const CELL = "px-4 py-3 text-[15px] text-text";
const COLS = "md:grid-cols-[1.4fr_1.4fr_1fr_1fr_auto]";

/** The person's working model tokens; revoking asks first and removes the row. */
export function TokenTable({
  tokens,
  onRevoke,
}: {
  tokens: ModelToken[];
  onRevoke: (token: ModelToken) => Promise<void>;
}) {
  const [target, setTarget] = useState<ModelToken | null>(null);

  if (tokens.length === 0) {
    return (
      <EmptyState
        icon={KeyRound}
        title="No model tokens yet"
        body="Create a token to call Zerolag's models from your own code. Its spend counts toward your daily cap."
      />
    );
  }

  return (
    <>
      <div role="table" aria-label="Model tokens" className="overflow-hidden rounded-card border border-border">
        <div role="rowgroup" className="hidden bg-surface-muted md:block">
          <div role="row" className={`grid ${COLS}`}>
            <span role="columnheader" className={HEAD}>
              Name
            </span>
            <span role="columnheader" className={HEAD}>
              Token
            </span>
            <span role="columnheader" className={HEAD}>
              Created
            </span>
            <span role="columnheader" className={HEAD}>
              Last used
            </span>
            <span role="columnheader" className={`${HEAD} w-28`}>
              <span className="sr-only">Actions</span>
            </span>
          </div>
        </div>
        <div role="rowgroup">
          {tokens.map((t) => (
            <div
              key={t.id}
              role="row"
              className={`flex flex-wrap items-center border-t border-border py-2 first:border-t-0 md:grid md:py-0 md:first:border-t ${COLS}`}
            >
              <span role="cell" className={`${CELL} order-1 min-w-0 flex-1 truncate pb-1 font-medium md:order-none md:pb-3`}>
                {t.name}
              </span>
              <span role="cell" className={`${CELL} order-3 basis-full py-0 font-mono text-[13px] text-muted md:order-none md:py-3 md:text-text`}>
                {t.prefix}…
              </span>
              <span role="cell" className={`${CELL} order-4 basis-full pt-0.5 pb-2 text-[13px] text-muted md:order-none md:py-3 md:text-[15px] md:text-text`}>
                <span className="md:sr-only">Created </span>
                {date(t.created_at)}
                <span className="md:hidden"> · Last used {t.last_used_at ? relativeTime(t.last_used_at) : "never"}</span>
              </span>
              <span role="cell" className={`${CELL} hidden md:block`}>
                {t.last_used_at ? relativeTime(t.last_used_at) : "Never"}
              </span>
              <span role="cell" className={`${CELL} order-2 pb-1 md:order-none md:w-28 md:pb-3 md:text-right`}>
                <Button variant="secondary" size="sm" aria-label={`Revoke ${t.name}`} onClick={() => setTarget(t)}>
                  Revoke
                </Button>
              </span>
            </div>
          ))}
        </div>
      </div>

      <ConfirmDialog
        open={!!target}
        onOpenChange={(o) => !o && setTarget(null)}
        title="Revoke this token?"
        description={
          <span className="break-words">
            {target?.name} stops working straight away: anything using it gets an error on its next call. This can&apos;t be
            undone.
          </span>
        }
        confirmLabel="Revoke token"
        destructive
        onConfirm={async () => {
          if (target) await onRevoke(target);
        }}
      />
    </>
  );
}
