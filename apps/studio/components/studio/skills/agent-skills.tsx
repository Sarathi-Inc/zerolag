"use client";

import { useEffect, useState, type ReactElement } from "react";
import Link from "next/link";
import { Plus } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { listSkills, setAgentSkills, withVersion, isBehind, type SkillPin, type SkillSummary } from "@/lib/skills";
import { Button } from "@/components/ui/button";
import { SkillPicker } from "./skill-picker";

export const MAX_AGENT_SKILLS = 20;
export const SKILLS_EMPTY = "This agent has no skills yet.";
export const SKILLS_OWNER_ONLY = "Only the agent's owner can change its skills.";
export const SKILL_GONE = "This skill isn't available.";
export const NEWER_VERSION = "Newer version";

export interface AgentSkillsState {
  pins: SkillPin[];
  /** the library; null while loading */
  library: SkillSummary[] | null;
  busy: boolean;
  error: string | null;
  /** the owner changes the list; a collaborator reads */
  canEdit: boolean;
}

export interface AgentSkillsHandlers {
  onAdd: () => void;
  onRemove: (name: string) => void;
  onUpdate: (name: string, version: number) => void;
}

const NOOP: AgentSkillsHandlers = { onAdd: () => {}, onRemove: () => {}, onUpdate: () => {} };

/** The latest version of each pinned skill, by name (a skill that's gone has none). */
export const latestOf = (library: SkillSummary[] | null, name: string): number | undefined =>
  library?.find((s) => s.name === name)?.version;

/** What the Skills block shows. */
export const agentSkillsView = (s: AgentSkillsState, on: AgentSkillsHandlers = NOOP): ReactElement => (
  <AgentSkillsView state={s} on={on} />
);

function AgentSkillsView({ state: s, on }: { state: AgentSkillsState; on: AgentSkillsHandlers }) {
  const full = s.pins.length >= MAX_AGENT_SKILLS;
  return (
    <div className="flex flex-col gap-3">
      {s.pins.length ? (
        <ul aria-label="Skills" className="flex flex-col divide-y divide-border">
          {s.pins.map((p) => {
            const latest = latestOf(s.library, p.name);
            const gone = s.library !== null && latest === undefined;
            const behind = isBehind(p, latest);
            return (
              <li key={p.name} className="flex items-center justify-between gap-3 py-3 first:pt-0 last:pb-0">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <Link href={`/skills/${encodeURIComponent(p.name)}`} className="font-medium text-text underline-offset-2 hover:underline">
                    {p.name}
                  </Link>
                  <span className="text-[13px] text-muted">v{p.version}</span>
                  {behind ? (
                    <span className="rounded-full bg-warning/15 px-2 py-0.5 text-xs font-medium text-warning">{NEWER_VERSION}</span>
                  ) : null}
                  {gone ? <span className="text-[13px] text-warning">{SKILL_GONE}</span> : null}
                </div>
                {s.canEdit ? (
                  <div className="flex shrink-0 items-center gap-1">
                    {behind && latest !== undefined ? (
                      <Button size="sm" variant="secondary" disabled={s.busy} aria-label={`Update ${p.name}`} onClick={() => on.onUpdate(p.name, latest)}>
                        Update
                      </Button>
                    ) : null}
                    <Button size="sm" variant="tertiary" disabled={s.busy} aria-label={`Remove ${p.name}`} onClick={() => on.onRemove(p.name)}>
                      Remove
                    </Button>
                  </div>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="text-muted">{SKILLS_EMPTY}</p>
      )}
      {s.error ? (
        <p role="alert" className="text-[14px] text-danger">
          {s.error}
        </p>
      ) : null}
      {s.canEdit ? (
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="secondary" size="sm" disabled={full || s.busy} onClick={on.onAdd}>
            <Plus aria-hidden="true" /> Add a skill
          </Button>
          {full ? <span className="text-[13px] text-muted">An agent can have up to {MAX_AGENT_SKILLS} skills.</span> : null}
        </div>
      ) : (
        <p className="text-[13px] text-muted">{SKILLS_OWNER_ONLY}</p>
      )}
    </div>
  );
}

/** An agent's Skills block: the skills its plan pins, with Add, Remove and Update. Every change
 *  is a new plan version put live at once (a built agent rebuilds beside the live version). */
export function AgentSkills({
  agentId,
  pins,
  canEdit,
  employee,
  onChanged,
}: {
  agentId: string;
  pins: SkillPin[];
  canEdit: boolean;
  employee: boolean;
  onChanged: () => void | Promise<void>;
}) {
  const [library, setLibrary] = useState<SkillSummary[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  const pinKey = pins.map((p) => `${p.name}@${p.version}`).join(",");

  useEffect(() => {
    let live = true;
    listSkills().then(
      (l) => live && setLibrary(l),
      () => {},
    );
    return () => {
      live = false;
    };
  }, [pinKey]);

  /** Saves `next`; on failure the list stays as it was and the API's sentence shows. */
  async function save(next: SkillPin[]): Promise<boolean> {
    setBusy(true);
    setError(null);
    try {
      await setAgentSkills(agentId, next);
      toast(employee ? "Saved. It uses these skills now." : "Saved. Zerolag is updating the agent with these skills.");
      await onChanged();
      return true;
    } catch (e) {
      setError(errorMessage(e, "Couldn't save the skills — try again."));
      return false;
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <AgentSkillsView
        state={{ pins, library, busy, error, canEdit }}
        on={{
          onAdd: () => setPicking(true),
          onRemove: (name) => void save(pins.filter((p) => p.name !== name)),
          onUpdate: (name, version) => void save(withVersion(pins, name, version)),
        }}
      />
      <SkillPicker
        open={picking}
        onOpenChange={setPicking}
        exclude={pins.map((p) => p.name)}
        onPick={async (s) => {
          await save([...pins, { name: s.name, version: s.version }]);
        }}
      />
    </>
  );
}
