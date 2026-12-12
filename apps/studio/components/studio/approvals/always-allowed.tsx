"use client";

import { useEffect, useState } from "react";
import { errorMessage } from "@/lib/api";
import {
  EMPTY_PERMISSIONS,
  groupByAgent,
  listAllPermissions,
  permissionText,
  revokePermission,
  type AgentPermission,
  type PermissionGroup,
} from "@/lib/approvals";
import { Button } from "@/components/ui/button";

const keyOf = (p: AgentPermission) => `${p.agent_id}/${p.app}/${p.action}`;

/** What every agent, Delegate included, may always do without asking: one list, grouped by
 *  agent, each with a Revoke. */
export function AlwaysAllowed() {
  const [groups, setGroups] = useState<PermissionGroup[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let live = true;
    listAllPermissions().then(
      (p) => live && setGroups(groupByAgent(p)),
      (e) => {
        if (!live) return;
        setGroups([]);
        setError(errorMessage(e));
      },
    );
    return () => {
      live = false;
    };
  }, [version]);

  async function revoke(p: AgentPermission) {
    setBusy(keyOf(p));
    setError(null);
    try {
      await revokePermission(p.agent_id, p.app, p.action);
      setVersion((v) => v + 1);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <section aria-labelledby="always-allowed-h" className="flex flex-col gap-3">
      <div>
        <h2 id="always-allowed-h" className="text-xl font-semibold text-text">
          Always allowed
        </h2>
        <p className="mt-1 text-[14px] text-muted">What your agents may do without asking first.</p>
      </div>
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      <div className="rounded-card border border-border bg-surface p-5">
        {groups === null ? (
          <p role="status" className="text-[15px] text-muted">
            Loading…
          </p>
        ) : groups.length === 0 ? (
          <p className="text-[15px] text-muted">{EMPTY_PERMISSIONS}</p>
        ) : (
          <div className="flex flex-col gap-5">
            {groups.map((g) => (
              <div key={g.agent_id} className="flex flex-col gap-2">
                <h3 className="text-[13px] font-semibold text-ink-3">{g.agent_name}</h3>
                <ul className="flex flex-col divide-y divide-border">
                  {g.permissions.map((p) => (
                    <li key={keyOf(p)} className="flex items-center justify-between gap-3 py-2 first:pt-0 last:pb-0">
                      <span className="min-w-0 text-[15px] break-words text-text">{permissionText(p)}</span>
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={busy === keyOf(p)}
                        onClick={() => void revoke(p)}
                        aria-label={`Revoke ${permissionText(p)} for ${g.agent_name}`}
                      >
                        Revoke
                      </Button>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
