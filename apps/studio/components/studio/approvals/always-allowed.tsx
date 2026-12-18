"use client";

import { useEffect, useState } from "react";
import { errorMessage } from "@/lib/api";
import {
  AUTO_LIMIT_LABEL,
  AUTO_LIMIT_MAX,
  BROAD_HINT,
  EMPTY_PERMISSIONS,
  getAutoLimit,
  groupByAgent,
  listAllPermissions,
  permissionText,
  revokePermission,
  runsText,
  setAutoLimit,
  type AgentPermission,
  type PermissionGroup,
} from "@/lib/approvals";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

const keyOf = (p: AgentPermission) => `${p.agent_id}/${p.id}`;

/** What every agent, Delegate included, may always do without asking: one list, grouped by
 *  agent, each rule with a Remove, and each agent's daily limit on automatic actions. */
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
      await revokePermission(p.agent_id, p.id);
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
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-[13px] font-semibold text-ink-3">{g.agent_name}</h3>
                  <DailyLimit agentId={g.agent_id} agentName={g.agent_name} />
                </div>
                <ul className="flex flex-col divide-y divide-border">
                  {g.permissions.map((p) => (
                    <li key={keyOf(p)} className="flex items-center justify-between gap-3 py-2 first:pt-0 last:pb-0">
                      <span className="min-w-0 break-words">
                        <span className="text-[15px] text-text">{permissionText(p)}</span>
                        {runsText(p.runs_7d) ? (
                          <span className="block text-xs text-muted">{runsText(p.runs_7d)}</span>
                        ) : null}
                        {p.broad ? <span className="block text-xs text-muted">{BROAD_HINT}</span> : null}
                      </span>
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={busy === keyOf(p)}
                        onClick={() => void revoke(p)}
                        aria-label={`Remove ${permissionText(p)} for ${g.agent_name}`}
                      >
                        Remove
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

/** How many actions this agent may run without asking in 24 hours; saved when it changes. */
function DailyLimit({ agentId, agentName }: { agentId: string; agentName: string }) {
  const [value, setValue] = useState<string>("");
  const [saved, setSaved] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    getAutoLimit(agentId).then(
      (n) => {
        if (!live) return;
        setSaved(n);
        setValue(String(n));
      },
      () => {},
    );
    return () => {
      live = false;
    };
  }, [agentId]);

  async function save() {
    const n = Number(value);
    if (!Number.isInteger(n) || n < 0 || n > AUTO_LIMIT_MAX) {
      setError("Choose a number from 0 to 2,000.");
      return;
    }
    if (n === saved) return;
    setError(null);
    try {
      setSaved(await setAutoLimit(agentId, n));
    } catch (e) {
      setError(errorMessage(e));
    }
  }

  if (saved === null) return null;
  return (
    <div className="flex flex-col items-end gap-1">
      <label className="flex items-center gap-2 text-xs text-muted">
        {AUTO_LIMIT_LABEL}
        <Input
          type="number"
          min={0}
          max={AUTO_LIMIT_MAX}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          onBlur={() => void save()}
          aria-label={`${AUTO_LIMIT_LABEL} for ${agentName}`}
          className="h-8 w-20"
        />
      </label>
      {error ? (
        <p role="alert" className="text-xs text-danger">
          {error}
        </p>
      ) : null}
    </div>
  );
}
