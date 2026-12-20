"use client";

import { useCallback, useEffect, useState } from "react";
import { CloudOff, MessageSquareText } from "lucide-react";
import { ApiError, errorMessage } from "@/lib/api";
import {
  acceptFeedback,
  dismissFeedback,
  listFeedback,
  relabelFeedback,
  savePreference,
  sortFeedback,
  type FeedbackCounts,
  type FeedbackItem,
  type FeedbackStep,
  type FeedbackLabel,
  type FeedbackStatus,
} from "@/lib/data";
import { relativeTime } from "@/components/studio/agent-row";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { EmptyState } from "@/components/studio/empty-state";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";

export const STATUS_FILTERS: { slug: FeedbackStatus | null; label: string }[] = [
  { slug: null, label: "All" },
  { slug: "case_waiting", label: "Waiting for you" },
  { slug: "received", label: "Received" },
  { slug: "case_added", label: "Test case added" },
  { slug: "preference", label: "Preference" },
  { slug: "duplicate", label: "Duplicate" },
  { slug: "dismissed", label: "Dismissed" },
  { slug: "proposed", label: "Proposed" },
  { slug: "live", label: "Live" },
  { slug: "reverted", label: "Reverted" },
];

export const LABELS: { slug: FeedbackLabel; label: string }[] = [
  { slug: "fix", label: "Fix" },
  { slug: "preference", label: "Preference" },
  { slug: "duplicate", label: "Duplicate" },
  { slug: "suspicious", label: "Suspicious" },
];

const LABEL_TEXT: Record<FeedbackLabel, string> = {
  unlabelled: "Not sorted yet",
  fix: "Fix",
  preference: "Preference",
  duplicate: "Duplicate",
  suspicious: "Suspicious",
};

/** Who gave it. Never the raw user id. `collaborator`: the reader is one, so the owner's own
 *  feedback is "The owner" (and a collaborator's is never "You": the server doesn't say which). */
export const whoText = (i: Pick<FeedbackItem, "source">, collaborator = false) =>
  i.source === "owner"
    ? collaborator
      ? "The owner"
      : "You"
    : i.source === "rollback"
      ? "Left by a rollback"
      : i.source === "collaborator"
        ? "A collaborator"
        : i.source === "token"
          ? collaborator
            ? "The owner's AI tool"
            : "Your AI tool"
        : i.source === "handoff"
          ? "Sent back by another agent"
          : i.source === "user"
            ? "Someone you shared it with"
            : "A user";

/** A step by its names: "gmail · GMAIL_SEND_EMAIL", or the tool, with Zerolag's sentence when it failed. */
export function stepText(s: FeedbackStep): string {
  const name = s.app && s.action ? `${s.app} · ${s.action}` : s.tool;
  return s.error ? `${name}: ${s.error}` : name;
}

export const ratingText = (r: "up" | "down") => (r === "up" ? "Rated 👍" : "Rated 👎");

/** Add as test case is offered while a draft exists and no case was made. */
export const canAccept = (i: FeedbackItem) => !!i.draft && !i.caseId && i.status !== "dismissed";

/** Dismiss is offered unless the item is dismissed or part of a version (proposed, live or reverted). */
export const canDismiss = (i: FeedbackItem) => !["dismissed", "proposed", "live", "reverted"].includes(i.status);

/** Save to their memory: a user's preference, on a chat agent that has memory. Owner-only (it
 *  writes into a live agent's memory of a real caller), so a collaborator never sees it. */
export const SAVED_NOTE = "Saved to their memory.";

export function canSavePreference(i: FeedbackItem, hasMemory: boolean, template: string): boolean {
  return i.statusNote !== SAVED_NOTE && i.hasUser && i.source === "caller" && i.label === "preference" && hasMemory && template === "chat";
}

export const ACCEPT_UP_QUESTION = "This answer was rated thumbs up. Add it as a test case anyway?";
export const ACCEPT_SUSPICIOUS_QUESTION = "This feedback was labelled suspicious. Add it as a test case anyway?";
/** The one 409 that means the agent can't have feedback; any other 409 is an error to show inline. */
export const TEMPLATE_GATE = "Saved test sets are for chat and io agents and AI employees.";

/** Where the empty inbox says ratings come from: an AI employee's own chat and routine runs, or
 *  an agent's Try and Runs tabs and its API. */
export const feedbackEmptyText = (template: string) =>
  template === "employee"
    ? "Rate an answer with the thumbs under it in this AI employee's chat or routine runs."
    : "Rate an answer with the thumbs in Try or Runs, or from your agent's API.";

/** The question to ask before adding an item as a test case; null when it can just open. */
export function acceptQuestion(i: Pick<FeedbackItem, "rating" | "label">): string | null {
  if (i.rating === "up") return ACCEPT_UP_QUESTION;
  return i.label === "suspicious" ? ACCEPT_SUSPICIOUS_QUESTION : null;
}

/** Whether a failed load means "this agent can't have feedback" (the template gate) or an error to show. */
export const isTemplateGate = (e: unknown) => e instanceof ApiError && e.status === 409 && e.detail === TEMPLATE_GATE;

export const unreadableText = (n: number) =>
  `${n} ${n === 1 ? "item" : "items"} couldn't be opened and ${n === 1 ? "is" : "are"} left out.`;

export interface FeedbackEditor {
  itemId: string;
  text: string;
  error: string | null;
}

export interface FeedbackListProps {
  items: FeedbackItem[];
  hasMemory: boolean;
  template: string;
  editor: FeedbackEditor | null;
  busyId: string | null;
  onAccept: (i: FeedbackItem) => void;
  onEditorText: (t: string) => void;
  onSaveCase: () => void;
  onCancelEditor: () => void;
  onDismiss: (i: FeedbackItem, reason: string) => void;
  onRelabel: (i: FeedbackItem, label: FeedbackLabel) => void;
  onSort: (i: FeedbackItem) => void;
  onSavePreference: (i: FeedbackItem) => void;
  /** the reader is a collaborator (who-did-what reads from their side) */
  collaborator?: boolean;
}

function Chip({ children }: { children: React.ReactNode }) {
  return <span className="rounded-full bg-surface-muted px-2 py-0.5 text-xs font-medium text-text">{children}</span>;
}

function Section({ title, text }: { title: string; text: string }) {
  return (
    <div className="flex flex-col gap-1">
      <p className="text-xs font-medium tracking-[0.08em] text-muted uppercase">{title}</p>
      <p className="max-h-48 overflow-auto text-[14px] leading-6 break-words whitespace-pre-wrap text-text">{text}</p>
    </div>
  );
}

function DismissBox({ onDismiss, disabled }: { onDismiss: (reason: string) => void; disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  return open ? (
    <div className="flex flex-wrap items-center gap-2">
      <input
        aria-label="Why dismiss it? (optional)"
        placeholder="Why? (optional)"
        maxLength={300}
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        className="rounded-input border border-border bg-bg px-2 py-1.5 text-[13px] text-text"
      />
      <Button size="sm" variant="secondary" disabled={disabled} onClick={() => onDismiss(reason.trim())}>
        Confirm dismiss
      </Button>
      <Button size="sm" variant="tertiary" onClick={() => setOpen(false)}>
        Cancel
      </Button>
    </div>
  ) : (
    <Button size="sm" variant="secondary" disabled={disabled} onClick={() => setOpen(true)}>
      Dismiss
    </Button>
  );
}

function ItemCard({ i, p }: { i: FeedbackItem; p: FeedbackListProps }) {
  const busy = p.busyId === i.id;
  const editing = p.editor?.itemId === i.id ? p.editor : null;
  const history = i.history ?? [];
  const note = i.statusNote;
  const rollback = i.source === "rollback"; // nobody rated these: the runs went wrong
  return (
    <li className="flex flex-col gap-3 p-4" data-testid="feedback-item">
      <div className="flex flex-wrap items-center gap-2 text-[13px] text-muted">
        <span className="font-medium text-text">{whoText(i, p.collaborator)}</span>
        {rollback ? null : <Chip>{ratingText(i.rating)}</Chip>}
        <Chip>{LABEL_TEXT[i.label]}</Chip>
        <span>{relativeTime(i.createdAt)}</span>
      </div>
      {i.note ? <p className="text-[13px] text-muted">{i.note}</p> : null}
      {i.labelReason ? <p className="text-[13px] text-muted">{i.labelReason}</p> : null}
      {i.correction ? <Section title="What it should have said" text={i.correction} /> : null}
      {i.step ? <Section title={i.step.status === "failed" ? "The step that went wrong" : "Its last step"} text={stepText(i.step)} /> : null}
      {i.output ? <Section title={rollback ? "The answer that went wrong" : "The answer that was rated"} text={i.output} /> : null}
      {history.length > 0 || i.input ? (
        <details className="text-[13px]">
          <summary className="cursor-pointer text-muted">Conversation</summary>
          <div className="mt-2 flex flex-col gap-2">
            {history.map((t, n) => (
              <p key={n} className="whitespace-pre-wrap text-text">
                <span className="font-medium">{t.role === "user" ? "User" : "Agent"}:</span> {t.content}
              </p>
            ))}
            {i.input ? (
              <p className="whitespace-pre-wrap text-text">
                <span className="font-medium">User:</span> {i.input}
              </p>
            ) : null}
          </div>
        </details>
      ) : null}
      <p className="text-[13px] text-text">
        {i.statusText}
        {note ? <span className="text-muted"> · {note}</span> : null}
      </p>
      {editing ? (
        <div className="flex flex-col gap-2">
          <label htmlFor={`case-${i.id}`} className="text-[13px] text-muted">
            The test case, as JSON
          </label>
          <Textarea
            id={`case-${i.id}`}
            value={editing.text}
            onChange={(e) => p.onEditorText(e.target.value)}
            rows={10}
            className="font-mono text-[13px]"
          />
          {editing.error ? (
            <p role="alert" className="text-[13px] text-danger">
              {editing.error}
            </p>
          ) : null}
          <div className="flex gap-2">
            <Button size="sm" disabled={busy} onClick={p.onSaveCase}>
              Save test
            </Button>
            <Button size="sm" variant="secondary" onClick={p.onCancelEditor}>
              Cancel
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          {canAccept(i) ? (
            <>
              <Button size="sm" disabled={busy} onClick={() => p.onAccept(i)}>
                Add as test case
              </Button>
              {i.rating === "up" ? <span className="text-[13px] text-muted">{ratingText("up")} — check before adding.</span> : null}
            </>
          ) : null}
          {!p.collaborator && canSavePreference(i, p.hasMemory, p.template) ? (
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => p.onSavePreference(i)}>
              Save to their memory
            </Button>
          ) : null}
          {i.rating === "down" && !i.caseId ? (
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => p.onSort(i)}>
              Sort again
            </Button>
          ) : null}
          <label className="sr-only" htmlFor={`label-${i.id}`}>
            Relabel
          </label>
          <select
            id={`label-${i.id}`}
            value={i.label === "unlabelled" ? "" : i.label}
            disabled={busy}
            onChange={(e) => p.onRelabel(i, e.target.value as FeedbackLabel)}
            className="rounded-input border border-border bg-bg px-2 py-1.5 text-[13px] text-text"
          >
            <option value="" disabled>
              Relabel…
            </option>
            {LABELS.map((l) => (
              <option key={l.slug} value={l.slug}>
                {l.label}
              </option>
            ))}
          </select>
          {canDismiss(i) ? <DismissBox disabled={busy} onDismiss={(r) => p.onDismiss(i, r)} /> : null}
        </div>
      )}
    </li>
  );
}

export function FeedbackList(p: FeedbackListProps) {
  return (
    <ul aria-label="Feedback" className="divide-y divide-border rounded-card border border-border bg-surface">
      {p.items.map((i) => (
        <ItemCard key={i.id} i={i} p={p} />
      ))}
    </ul>
  );
}

export function StatusChips({
  counts,
  active,
  onPick,
}: {
  counts: FeedbackCounts | null;
  active: FeedbackStatus | null;
  onPick: (s: FeedbackStatus | null) => void;
}) {
  const total = counts ? Object.values(counts).reduce((a, b) => a + b, 0) : 0;
  return (
    <div role="group" aria-label="Filter feedback" className="flex flex-wrap gap-2">
      {STATUS_FILTERS.map((f) => (
        <Button
          key={f.label}
          size="sm"
          variant={f.slug === active ? "primary" : "secondary"}
          aria-pressed={f.slug === active}
          onClick={() => onPick(f.slug)}
        >
          {f.label} {counts ? (f.slug ? counts[f.slug] : total) : ""}
        </Button>
      ))}
    </div>
  );
}

/** Learning's feedback inbox: ratings from you and from your users, sorted for you to act on. */
export function ProjectFeedback({
  projectId,
  hasMemory,
  template,
  collaborator = false,
}: {
  projectId: string;
  hasMemory: boolean;
  template: string;
  collaborator?: boolean;
}) {
  const [items, setItems] = useState<FeedbackItem[] | null>(null);
  const [counts, setCounts] = useState<FeedbackCounts | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [filter, setFilter] = useState<FeedbackStatus | null>(null);
  const [gate, setGate] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [editor, setEditor] = useState<FeedbackEditor | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [askUp, setAskUp] = useState<FeedbackItem | null>(null);
  const [unreadable, setUnreadable] = useState(0);

  useEffect(() => {
    let live = true;
    listFeedback(projectId, { status: filter }).then(
      (d) => {
        if (!live) return;
        setItems(d.items);
        setCounts(d.counts);
        setCursor(d.nextCursor);
        setUnreadable(d.unreadable ?? 0);
        setFailed(false);
      },
      (e) => {
        if (!live) return;
        if (isTemplateGate(e)) setGate(e.detail);
        else if (e instanceof ApiError) {
          setError(errorMessage(e, "Zerolag couldn't load the feedback — try again."));
          setItems((all) => all ?? []);
        } else setFailed(true);
      },
    );
    return () => {
      live = false;
    };
  }, [projectId, filter, attempt]);

  const reload = useCallback(() => setAttempt((n) => n + 1), []);

  const act = useCallback(
    async (i: FeedbackItem, call: () => Promise<FeedbackItem>) => {
      setBusyId(i.id);
      setError(null);
      try {
        await call();
        setEditor(null);
        reload();
        return true;
      } catch (e) {
        setError(errorMessage(e, "Zerolag couldn't do that — try again."));
        return false;
      } finally {
        setBusyId(null);
      }
    },
    [reload],
  );

  function openEditor(i: FeedbackItem) {
    setEditor({ itemId: i.id, text: JSON.stringify(i.draft ?? {}, null, 2), error: null });
  }

  async function saveCase() {
    if (!editor) return;
    let parsed: unknown;
    try {
      parsed = JSON.parse(editor.text);
    } catch {
      setEditor({ ...editor, error: "That isn't valid JSON." });
      return;
    }
    const item = items?.find((x) => x.id === editor.itemId);
    if (!item) return;
    setBusyId(item.id);
    try {
      await acceptFeedback(projectId, item.id, parsed);
      setEditor(null);
      reload();
    } catch (e) {
      setEditor({ ...editor, error: errorMessage(e, "Zerolag couldn't save the test case — try again.") });
    } finally {
      setBusyId(null);
    }
  }

  async function more() {
    if (!cursor) return;
    try {
      const d = await listFeedback(projectId, { status: filter, cursor });
      setItems((all) => [...(all ?? []), ...d.items.filter((x) => !(all ?? []).some((y) => y.id === x.id))]);
      setCursor(d.nextCursor);
    } catch (e) {
      setError(errorMessage(e, "Couldn't load more — try again."));
    }
  }

  return (
    <section aria-labelledby="fb-h" className="flex flex-col gap-4">
      <div>
        <h2 id="fb-h" className="text-xl font-semibold text-text">
          Feedback
        </h2>
        <p className="mt-1 text-[13px] text-muted">
          {template === "employee"
            ? "Your thumbs on its answers. Corrections can become saved tests, so the AI employee keeps what you taught it."
            : "Thumbs from you and your users. Corrections can become saved tests, so the agent keeps what you taught it."}
        </p>
      </div>
      {gate ? (
        <EmptyState icon={MessageSquareText} title="No feedback for this agent" body={gate} />
      ) : failed ? (
        <EmptyState
          icon={CloudOff}
          title="Can't load the feedback"
          body="Check your connection and try again."
          action={<Button onClick={() => { setFailed(false); reload(); }}>Retry</Button>}
        />
      ) : (
        <>
          {/* the inbox sits in Learning, under the improve panel's own suggestion */}
          <StatusChips counts={counts} active={filter} onPick={(s) => { setItems(null); setFilter(s); }} />
          {error ? (
            <p role="alert" className="text-[13px] text-danger">
              {error}
            </p>
          ) : null}
          {unreadable > 0 ? <p className="text-[13px] text-muted">{unreadableText(unreadable)}</p> : null}
          {!items ? (
            <div aria-busy="true" className="flex flex-col gap-3">
              {[0, 1].map((n) => (
                <Skeleton key={n} className="h-[96px] rounded-card" />
              ))}
            </div>
          ) : items.length === 0 ? (
            <EmptyState
              icon={MessageSquareText}
              title="No feedback yet"
              body={feedbackEmptyText(template)}
            />
          ) : (
            <>
              <FeedbackList
                collaborator={collaborator}
                items={items}
                hasMemory={hasMemory}
                template={template}
                editor={editor}
                busyId={busyId}
                onAccept={(i) => (acceptQuestion(i) ? setAskUp(i) : openEditor(i))}
                onEditorText={(t) => setEditor((e) => (e ? { ...e, text: t } : e))}
                onSaveCase={saveCase}
                onCancelEditor={() => setEditor(null)}
                onDismiss={(i, r) => void act(i, () => dismissFeedback(projectId, i.id, r))}
                onRelabel={(i, l) => void act(i, () => relabelFeedback(projectId, i.id, l))}
                onSort={(i) => void act(i, () => sortFeedback(projectId, i.id))}
                onSavePreference={(i) => void act(i, () => savePreference(projectId, i.id))}
              />
              {cursor ? (
                <div>
                  <Button variant="secondary" onClick={more}>
                    Load more
                  </Button>
                </div>
              ) : null}
            </>
          )}
        </>
      )}
      <ConfirmDialog
        open={askUp !== null}
        onOpenChange={(o) => !o && setAskUp(null)}
        title={(askUp && acceptQuestion(askUp)) ?? ACCEPT_UP_QUESTION}
        description={
          askUp?.rating !== "up"
            ? "Suspicious feedback may be an attempt to instruct the agent. Add it only if you've read it and it's fine."
            : "Thumbs-up answers are usually fine as they are. Add it only if you want it checked from now on."
        }
        confirmLabel="Add anyway"
        onConfirm={() => {
          if (askUp) openEditor(askUp);
          setAskUp(null);
        }}
      />
    </section>
  );
}
