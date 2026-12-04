"use client";

import { useEffect, useState } from "react";
import { errorMessage } from "@/lib/api";
import {
  EMPTY_PERMISSIONS,
  actionName,
  appName,
  listPermissions,
  revokePermission,
  type Permission,
} from "@/lib/approvals";
import { Button } from "@/components/ui/button";

/** The actions this agent may always do without asking, each with a Revoke. */
export function Permissions({ agentId }: { agentId: string }) {
  const [items, setItems] = useState<Permission[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const [version, setVersion] = useState(0);
  useEffect(() => {
    let live = true;
    listPermissions(agentId).then(
      (p) => live && setItems(p),
      (e) => {
        if (!live) return;
        setItems([]);
        setError(errorMessage(e));
      },
    );
    return () => {
      live = false;
    };
  }, [agentId, version]);

  async function revoke(p: Permission) {
    const key = `${p.app}/${p.action}`;
    setBusy(key);
    setError(null);
    try {
      await revokePermission(agentId, p.app, p.action);
      setVersion((v) => v + 1);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <section aria-labelledby="always-h" className="flex flex-col gap-3">
      <h2 id="always-h" className="text-xl font-semibold text-text">
        Always allowed
      </h2>
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      <div className="rounded-card border border-border bg-surface p-5">
        {items === null ? (
          <p role="status" className="text-[15px] text-muted">
            Loading…
          </p>
        ) : items.length === 0 ? (
          <p className="text-[15px] text-muted">{EMPTY_PERMISSIONS}</p>
        ) : (
          <ul className="flex flex-col divide-y divide-border">
            {items.map((p) => (
              <li key={`${p.app}/${p.action}`} className="flex items-center justify-between gap-3 py-2 first:pt-0 last:pb-0">
                <span className="min-w-0 text-[15px] text-text">
                  {appName(p.app)} · {actionName(p.action)}
                </span>
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={busy === `${p.app}/${p.action}`}
                  onClick={() => void revoke(p)}
                  aria-label={`Revoke ${appName(p.app)} ${actionName(p.action)}`}
                >
                  Revoke
                </Button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
