"use client";

import { useEffect, useState, type ReactElement } from "react";
import { Plus } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { getCanAsk, getCanAskOptions, setCanAsk, type CanAskMember } from "@/lib/data/handoffs";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

/** The most agents an AI employee can ask (the API refuses more). */
export const CAN_ASK_MAX = 8;
export const CAN_ASK_EMPTY = "It doesn't hand work to other agents.";
export const CAN_ASK_LEAD_NOTE = "This list comes from its team plan; approving a new team plan replaces it.";

const kindWord = (m: Pick<CanAskMember, "kind">) => (m.kind === "employee" ? "AI employee" : "Agent");
/** Why a member can't be asked right now: an agent that isn't deployed, or a paused employee. */
const notReady = (m: Pick<CanAskMember, "kind">) => (m.kind === "employee" ? "Paused" : "Not deployed");

export interface CanAskViewState {
  /** the saved list; null while loading */
  members: CanAskMember[] | null;
  /** the owner's list as edited (unsaved until Save) */
  selection: CanAskMember[] | null;
  /** what could be added; null while loading (and always for a collaborator) */
  options: CanAskMember[] | null;
  picking: boolean;
  busy: boolean;
  /** the API's sentence when the list was refused */
  error: string | null;
  /** it leads a team: its team plan owns the list */
  isLead: boolean;
  /** the owner edits; a collaborator reads */
  canEdit: boolean;
}

export interface CanAskHandlers {
  onAdd: (m: CanAskMember) => void;
  onRemove: (id: string) => void;
  onPick: (open: boolean) => void;
  onSave: () => void;
  onUndo: () => void;
}

const NOOP: CanAskHandlers = { onAdd: () => {}, onRemove: () => {}, onPick: () => {}, onSave: () => {}, onUndo: () => {} };

/** The options not on the list yet. */
export const pickable = (options: CanAskMember[], selection: CanAskMember[]) =>
  options.filter((o) => !selection.some((s) => s.project_id === o.project_id));

const ids = (list: CanAskMember[] | null) => (list ?? []).map((m) => m.project_id).join(",");
const isDirty = (s: Pick<CanAskViewState, "members" | "selection">) => ids(s.members) !== ids(s.selection);

/** The list and, for the owner, what could be added. A collaborator gets the names its plan
 *  already shows and nothing is asked of the API (the list is the owner's). */
export async function loadCanAsk(
  projectId: string,
  canEdit: boolean,
  shown: CanAskMember[],
): Promise<{ members: CanAskMember[]; options: CanAskMember[] | null }> {
  if (!canEdit) return { members: shown, options: null };
  const [members, options] = await Promise.all([getCanAsk(projectId), getCanAskOptions(projectId).catch(() => [])]);
  return { members, options };
}

export type SaveOutcome = { members: CanAskMember[] } | { error: string };

export async function saveCanAsk(projectId: string, selection: CanAskMember[]): Promise<SaveOutcome> {
  try {
    return { members: await setCanAsk(projectId, selection.map((m) => m.project_id)) };
  } catch (e) {
    return { error: errorMessage(e, "Couldn't save the list — try again.") };
  }
}

/** After Save: the saved list as the API returned it, or its sentence with the owner's
 *  unsaved selection kept. */
export function afterSave(s: CanAskViewState, outcome: SaveOutcome): CanAskViewState {
  if ("error" in outcome) return { ...s, busy: false, error: outcome.error };
  return { ...s, busy: false, error: null, members: outcome.members, selection: outcome.members, picking: false };
}

function Row({ m, onRemove, busy }: { m: CanAskMember; onRemove?: () => void; busy: boolean }) {
  return (
    <li className="flex items-start justify-between gap-3 py-3 first:pt-0 last:pb-0">
      <div className="flex min-w-0 flex-col gap-0.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{m.name}</span>
          <span className="text-[13px] text-muted">{kindWord(m)}</span>
          {m.ready ? null : <StatusChip status={m.kind === "employee" ? "paused" : "draft"} label={notReady(m)} />}
        </div>
        {m.job ? <span className="text-[14px] text-muted">{m.job}</span> : null}
      </div>
      {onRemove ? (
        <Button variant="tertiary" size="sm" aria-label={`Remove ${m.name}`} disabled={busy} onClick={onRemove}>
          Remove
        </Button>
      ) : null}
    </li>
  );
}

/** What the Can ask block shows. */
export function canAskView(s: CanAskViewState, on: CanAskHandlers = NOOP): ReactElement {
  const list = s.canEdit ? s.selection : s.members;
  if (list === null) return <Skeleton className="h-16 w-full" />;
  const full = list.length >= CAN_ASK_MAX;
  const dirty = s.canEdit && isDirty(s);
  const choices = s.options ? pickable(s.options, list) : [];
  return (
    <div className="flex flex-col gap-3">
      {list.length ? (
        <ul aria-label="Can ask" className="flex flex-col divide-y divide-border">
          {list.map((m) => (
            <Row key={m.project_id} m={m} busy={s.busy} onRemove={s.canEdit ? () => on.onRemove(m.project_id) : undefined} />
          ))}
        </ul>
      ) : (
        <p className="text-muted">{CAN_ASK_EMPTY}</p>
      )}
      {s.canEdit && s.picking ? (
        <div role="group" aria-label="Agents to add" className="flex flex-col gap-2 rounded-input border border-border p-3">
          {s.options === null ? (
            <Skeleton className="h-8 w-full" />
          ) : choices.length ? (
            <ul className="flex flex-col gap-1">
              {choices.map((o) => (
                <li key={o.project_id}>
                  <button
                    type="button"
                    aria-label={`Add ${o.name}`}
                    onClick={() => on.onAdd(o)}
                    className="flex w-full min-w-0 flex-col items-start rounded-button px-2 py-1.5 text-left hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
                  >
                    <span className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">{o.name}</span>
                      <span className="text-[13px] text-muted">{kindWord(o)}</span>
                      {o.ready ? null : <StatusChip status={o.kind === "employee" ? "paused" : "draft"} label={notReady(o)} />}
                    </span>
                    {o.job ? <span className="text-[13px] text-muted">{o.job}</span> : null}
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-[14px] text-muted">No other agents to add. Deploy an agent or make another AI employee first.</p>
          )}
          <div>
            <Button variant="tertiary" size="sm" onClick={() => on.onPick(false)}>
              Close
            </Button>
          </div>
        </div>
      ) : null}
      {s.error ? (
        <p role="alert" className="text-[14px] text-danger">
          {s.error}
        </p>
      ) : null}
      {s.canEdit ? (
        <div className="flex flex-wrap items-center gap-2">
          {s.picking ? null : (
            <Button variant="secondary" size="sm" disabled={full || s.busy} onClick={() => on.onPick(true)}>
              <Plus aria-hidden="true" /> Add
            </Button>
          )}
          {dirty ? (
            <>
              <Button size="sm" disabled={s.busy} onClick={on.onSave}>
                Save
              </Button>
              <Button variant="tertiary" size="sm" disabled={s.busy} onClick={on.onUndo}>
                Undo changes
              </Button>
            </>
          ) : null}
          {full ? <span className="text-[13px] text-muted">It can ask up to {CAN_ASK_MAX} agents.</span> : null}
        </div>
      ) : null}
      {s.isLead ? <p className="text-[13px] text-muted">{CAN_ASK_LEAD_NOTE}</p> : null}
    </div>
  );
}

/** The Can ask block: the agents this AI employee may hand work to. The owner edits it; a
 *  collaborator reads the names its plan already shows (`shown`). */
export function CanAsk({
  projectId,
  isLead,
  canEdit,
  shown = [],
}: {
  projectId: string;
  isLead: boolean;
  canEdit: boolean;
  shown?: CanAskMember[];
}) {
  const [s, setS] = useState<CanAskViewState>({
    members: null,
    selection: null,
    options: null,
    picking: false,
    busy: false,
    error: null,
    isLead,
    canEdit,
  });
  const shownKey = ids(shown);

  useEffect(() => {
    let live = true;
    loadCanAsk(projectId, canEdit, shown).then(
      (r) => live && setS((p) => ({ ...p, members: r.members, selection: r.members, options: r.options })),
      (e) => {
        if (!live) return;
        setS((p) => ({ ...p, members: [], selection: [], options: [] }));
        toast(errorMessage(e, "Couldn't load who it can ask."));
      },
    );
    return () => {
      live = false;
    };
    // `shown` is compared by its ids
  }, [projectId, canEdit, shownKey]); // eslint-disable-line react-hooks/exhaustive-deps

  async function save() {
    const selection = s.selection ?? [];
    setS((p) => ({ ...p, busy: true, error: null }));
    const outcome = await saveCanAsk(projectId, selection);
    setS((p) => afterSave(p, outcome));
    if (!("error" in outcome)) toast("Saved. It can ask these agents now.");
  }

  return canAskView(
    { ...s, isLead, canEdit },
    {
      onAdd: (m) => setS((p) => ({ ...p, picking: false, error: null, selection: [...(p.selection ?? []), m] })),
      onRemove: (id) => setS((p) => ({ ...p, error: null, selection: (p.selection ?? []).filter((m) => m.project_id !== id) })),
      onPick: (open) => setS((p) => ({ ...p, picking: open })),
      onSave: () => void save(),
      onUndo: () => setS((p) => ({ ...p, error: null, picking: false, selection: p.members })),
    },
  );
}
