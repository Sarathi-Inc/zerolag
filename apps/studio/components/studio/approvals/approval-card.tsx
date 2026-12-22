"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { CheckCircle2, Clock, Pencil, TriangleAlert, XCircle } from "lucide-react";
import { errorMessage } from "@/lib/api";
import {
  askedWhile,
  chainLine,
  decidedViaLine,
  DECLINE_REASON_HINT,
  DECLINE_REASON_LABEL,
  DECLINE_REASON_MAX,
  EXPIRED_TEXT,
  POLL_EVERY_MS,
  POLL_MAX_MS,
  STATUS_WORDS,
  actionName,
  agentSays,
  appName,
  alwaysAllowBody,
  applyEdits,
  approveButton,
  canAlwaysAllow,
  defaultChoice,
  decide,
  declineBody,
  expiresIn,
  getApproval,
  isBrowserItem,
  isLoginRequest,
  itemTitle,
  isEditable,
  isExpired,
  isOpen,
  isRunning,
  itemResult,
  previewRows,
  riskLabel,
  screenshotUrl,
  sharedCardLine,
  selectionCount,
  type AlwaysAllowOption,
  type Approval,
  type ApprovalItem,
} from "@/lib/approvals";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

const initialSelection = (a: Approval) =>
  Object.fromEntries(a.items.map((i) => [i.id, a.status === "pending" ? true : i.selected]));

function RiskChip({ risk }: { risk: string }) {
  const hot = risk === "delete" || risk === "pay";
  return (
    <span
      className={cn(
        "inline-flex h-6 items-center rounded-full px-2.5 text-xs font-medium",
        hot ? "bg-surface-muted text-danger" : "bg-surface-muted text-text",
      )}
    >
      {riskLabel(risk)}
    </span>
  );
}

/** A browser step: the site and the element first, then the page as it looked. */
function BrowserStep({ approvalId, item }: { approvalId: string; item: ApprovalItem }) {
  const host = typeof item.args?.host === "string" ? item.args.host : "";
  const element = typeof item.args?.element === "string" ? item.args.element : "";
  return (
    <div className="mb-3 flex flex-col gap-2">
      {host ? <p className="text-[17px] font-semibold text-text">{host}</p> : null}
      {element ? <p className="text-[15px] font-medium text-text">{element}</p> : null}
      {item.has_screenshot ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img
          src={screenshotUrl(approvalId, item.id)}
          alt={`The page${host ? ` on ${host}` : ""} before this step`}
          className="max-h-80 w-full rounded-input border border-border object-contain object-top"
        />
      ) : null}
    </div>
  );
}

function Rows({
  item,
  editing,
  edits,
  onEdit,
}: {
  item: ApprovalItem;
  editing: boolean;
  edits: Record<string, string>;
  onEdit: (key: string, value: string) => void;
}) {
  const rows = previewRows(item.args);
  if (!item.args) return <p className="text-[13px] text-muted">The details couldn&apos;t be shown.</p>;
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-[13px]">
      {rows.map((r) => {
        const value = edits[r.key] ?? r.value;
        return (
          <div key={r.key} className="contents">
            <dt className="text-muted">{r.label}</dt>
            <dd className="min-w-0 text-text">
              {editing && r.editable ? (
                r.long ? (
                  <Textarea aria-label={r.label} value={value} onChange={(e) => onEdit(r.key, e.target.value)} className="min-h-24" />
                ) : (
                  <Input aria-label={r.label} value={value} onChange={(e) => onEdit(r.key, e.target.value)} />
                )
              ) : (
                <span className="break-words whitespace-pre-wrap">{value}</span>
              )}
            </dd>
          </div>
        );
      })}
    </dl>
  );
}

/** The optional "Why not?" field shown after Reject is pressed. */
export function DeclineReason({
  value,
  onChange,
  onSubmit,
  onCancel,
  busy,
  remembers = false,
}: {
  value: string;
  onChange: (v: string) => void;
  onSubmit: () => void;
  onCancel: () => void;
  busy: boolean;
  /** only the Assistant's and AI employees' approvals offer the reason as a memory */
  remembers?: boolean;
}) {
  return (
    <div className="flex flex-col gap-2">
      <label className="flex flex-col gap-1 text-[13px] font-medium text-text">
        {DECLINE_REASON_LABEL}
        <Textarea
          value={value}
          maxLength={DECLINE_REASON_MAX}
          onChange={(e) => onChange(e.target.value)}
          className="min-h-16 font-normal"
        />
      </label>
      {remembers ? <p className="text-xs text-muted">{DECLINE_REASON_HINT}</p> : null}
      <div className="flex gap-2">
        <Button variant="secondary" onClick={onSubmit} disabled={busy}>
          Reject
        </Button>
        <Button variant="tertiary" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

/** Which collaborator's test asked for it; nothing for the owner's own. */
export function RequestedBy({ approval }: { approval: Pick<Approval, "requestedByEmail"> }) {
  if (!approval.requestedByEmail) return null;
  return <p className="mt-0.5 text-xs text-muted">{askedWhile(approval.requestedByEmail)}</p>;
}

/** A card on a colleague's shared connection: who asked and whose app it is, or who the person who
 *  asked waits for. Nothing on any other card. */
export function SharedCardLine({ approval }: { approval: Pick<Approval, "shared_connection" | "can_decide"> }) {
  const line = sharedCardLine(approval);
  return line ? <p className="mt-0.5 text-xs break-words text-muted">{line}</p> : null;
}

/** The hand-off chain that led here ("Asked by A → B → C"); nothing without one. */
export function ChainLine({ approval }: { approval: Pick<Approval, "chain"> }) {
  const line = chainLine(approval.chain);
  return line ? <p className="mt-0.5 text-xs break-words text-muted">{line}</p> : null;
}

/** Which app answered it ("Approved in Billing app · Priya"); nothing when answered here. */
export function DecidedVia({ approval }: { approval: Pick<Approval, "status" | "decided_via"> }) {
  const line = decidedViaLine(approval);
  return line ? <p className="mt-0.5 text-xs break-words text-muted">{line}</p> : null;
}

/** One approval: what will happen (app, action, exact details) first, the agent's own words second. */
export function ApprovalCard({
  id,
  compact = false,
  onDecided,
}: {
  id: string;
  compact?: boolean;
  onDecided?: () => void;
}) {
  const [approval, setApproval] = useState<Approval | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [editing, setEditing] = useState(false);
  const [edits, setEdits] = useState<Record<string, Record<string, string>>>({});
  const [always, setAlways] = useState<Record<string, boolean>>({});
  const [choices, setChoices] = useState<Record<string, AlwaysAllowOption["choice"]>>({});
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [declining, setDeclining] = useState(false);
  const [reason, setReason] = useState("");
  const startedPolling = useRef<number | null>(null);

  const load = useCallback(async () => {
    try {
      const a = await getApproval(id);
      setApproval(a);
      setSelected((prev) => (Object.keys(prev).length ? prev : initialSelection(a)));
      return a;
    } catch (e) {
      setError(errorMessage(e));
      return null;
    }
  }, [id]);

  useEffect(() => {
    let live = true;
    getApproval(id).then(
      (a) => {
        if (!live) return;
        setApproval(a);
        setSelected((prev) => (Object.keys(prev).length ? prev : initialSelection(a)));
      },
      (e) => live && setError(errorMessage(e)),
    );
    return () => {
      live = false;
    };
  }, [id]);

  // After a decision, poll until everything has run (at most two minutes).
  const running = approval ? isRunning(approval) : false;
  useEffect(() => {
    if (!running) return;
    startedPolling.current ??= Date.now();
    const t = window.setInterval(() => {
      if (Date.now() - (startedPolling.current ?? 0) > POLL_MAX_MS) return window.clearInterval(t);
      void load().then((a) => a && !isRunning(a) && onDecided?.());
    }, POLL_EVERY_MS);
    return () => window.clearInterval(t);
  }, [running, load, onDecided]);

  if (!approval) {
    return (
      <div className="rounded-card border border-border bg-surface p-5 text-[13px] text-muted" role={error ? "alert" : "status"}>
        {error ?? "Loading…"}
      </div>
    );
  }

  // Waiting on someone else's answer (the approver of a shared connection): read only here.
  const open = isOpen(approval) && approval.can_decide !== false;
  const expired = isExpired(approval);
  const n = selectionCount(selected);
  const btn = approveButton(approval.items, selected, confirming);

  async function submit(approve: boolean, confirmPay = false) {
    if (!approval) return;
    setBusy(true);
    setError(null);
    try {
      const chosen = approval.items.filter((i) => selected[i.id]).map((i) => i.id);
      const body = approve
        ? {
            approve: true,
            selected: chosen,
            confirm_pay: confirmPay,
            edits: Object.fromEntries(
              Object.entries(edits)
                .filter(([itemId]) => chosen.includes(itemId))
                .map(([itemId, e]) => [itemId, applyEdits(approval.items.find((i) => i.id === itemId)?.args ?? {}, e)]),
            ),
            always_allow: alwaysAllowBody(chosen, always, choices),
          }
        : declineBody(reason);
      await decide(approval.id, body);
      setEditing(false);
      setConfirming(false);
      setDeclining(false);
      startedPolling.current = null;
      const a = await load();
      if (a && !isRunning(a)) onDecided?.();
    } catch (e) {
      setError(errorMessage(e));
      setConfirming(false);
    } finally {
      setBusy(false);
    }
  }

  function onApprove() {
    if (btn.step === "confirm") return void submit(true, true);
    if (approval && approval.items.some((i) => i.risk === "pay" && selected[i.id])) return setConfirming(true);
    void submit(true);
  }

  const toggle = (item: ApprovalItem, v: boolean) => {
    setConfirming(false);
    setSelected((s) => ({ ...s, [item.id]: v }));
  };

  return (
    <article
      aria-label={`Approval from ${approval.agent_name}`}
      className={cn("flex flex-col gap-4 rounded-card border border-border bg-surface", compact ? "p-4" : "p-5")}
    >
      <header className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="text-[15px] font-semibold text-text">{approval.agent_name} wants to do this</h3>
          <ChainLine approval={approval} />
          {approval.source ? <p className="mt-0.5 text-xs text-muted">{approval.source}</p> : null}
          <RequestedBy approval={approval} />
          <SharedCardLine approval={approval} />
          <DecidedVia approval={approval} />
          <p className="mt-0.5 flex items-center gap-1 text-xs text-muted">
            <Clock className="size-3.5" aria-hidden="true" />
            {isOpen(approval) ? expiresIn(approval.expires_at) : STATUS_WORDS[approval.status]}
          </p>
        </div>
        {compact ? (
          <Link href="/approvals" className="text-[13px] font-medium text-primary-ink hover:underline">
            Open in Approvals
          </Link>
        ) : null}
      </header>

      {expired ? <p className="text-[13px] text-muted">{EXPIRED_TEXT}</p> : null}

      <ul className="flex flex-col gap-3">
        {approval.items.map((item) => {
          const result = itemResult(item);
          return (
            <li key={item.id} className="flex flex-col gap-2 rounded-input border border-border p-3">
              <div className="flex items-start gap-3">
                {open ? (
                  <Checkbox
                    checked={!!selected[item.id]}
                    onCheckedChange={(v) => toggle(item, v === true)}
                    aria-label={`Approve ${appName(item.app)} ${actionName(item.action)}`}
                    className="mt-1"
                  />
                ) : null}
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[15px] font-medium text-text">
                      {itemTitle(item)}
                    </span>
                    <RiskChip risk={item.risk} />
                  </div>
                </div>
              </div>
              <div className={open ? "pl-7" : ""}>
                {item.note ? <p className="mb-2 text-[13px] text-ink-3">{item.note}</p> : null}
                {isBrowserItem(item) && !isLoginRequest(item) ? <BrowserStep approvalId={approval.id} item={item} /> : null}
                <Rows
                  item={item}
                  editing={open && editing && !!selected[item.id] && isEditable(item)}
                  edits={edits[item.id] ?? {}}
                  onEdit={(k, v) => setEdits((e) => ({ ...e, [item.id]: { ...e[item.id], [k]: v } }))}
                />
                {item.label ? <p className="mt-2 text-xs text-muted">{agentSays(item.label)}</p> : null}
                {open && selected[item.id] && canAlwaysAllow(approval, item) ? (
                  <AlwaysAllowChoice
                    item={item}
                    on={!!always[item.id]}
                    choice={choices[item.id] ?? defaultChoice(item.always_allow_options ?? [])}
                    onToggle={(v) => setAlways((a) => ({ ...a, [item.id]: v }))}
                    onChoose={(c) => setChoices((x) => ({ ...x, [item.id]: c }))}
                  />
                ) : open && item.always_asks ? (
                  <p className="mt-2 text-[13px] text-muted">{item.always_asks}</p>
                ) : null}
                {result ? (
                  <p
                    className={cn("mt-2 flex items-center gap-1.5 text-[13px]", result.ok ? "text-success" : "text-danger")}
                    role="status"
                  >
                    {result.ok ? (
                      <CheckCircle2 className="size-4" aria-hidden="true" />
                    ) : (
                      <XCircle className="size-4" aria-hidden="true" />
                    )}
                    {result.text}
                  </p>
                ) : null}
              </div>
            </li>
          );
        })}
      </ul>

      {approval.summary ? <p className="text-xs text-muted">{agentSays(approval.summary)}</p> : null}

      {confirming ? (
        <p role="alert" className="flex items-center gap-1.5 text-[13px] text-danger">
          <TriangleAlert className="size-4" aria-hidden="true" /> This will spend money. Confirm the payment to go ahead.
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      {running ? (
        <p role="status" className="text-[13px] text-muted">
          Running…
        </p>
      ) : null}

      {open && declining ? (
        <DeclineReason
          value={reason}
          onChange={setReason}
          onSubmit={() => void submit(false)}
          onCancel={() => setDeclining(false)}
          busy={busy}
          remembers={!!approval.remembers}
        />
      ) : open ? (
        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={onApprove} disabled={busy || n === 0} variant={btn.step === "confirm" ? "destructive" : "primary"}>
            {btn.label}
          </Button>
          <Button variant="secondary" onClick={() => setDeclining(true)} disabled={busy}>
            Reject
          </Button>
          {approval.items.some(isEditable) ? (
            <Button variant="tertiary" onClick={() => setEditing((v) => !v)} disabled={busy} aria-pressed={editing}>
              <Pencil aria-hidden="true" /> {editing ? "Done editing" : "Edit"}
            </Button>
          ) : null}
        </div>
      ) : null}
    </article>
  );
}

/** "Always allow" as the rule it saves: one sentence, or two choices (these recipients, or
 *  anyone at their company's domain). */
function AlwaysAllowChoice({
  item,
  on,
  choice,
  onToggle,
  onChoose,
}: {
  item: ApprovalItem;
  on: boolean;
  choice: AlwaysAllowOption["choice"];
  onToggle: (v: boolean) => void;
  onChoose: (c: AlwaysAllowOption["choice"]) => void;
}) {
  const options = item.always_allow_options ?? [];
  const one = options.length === 1;
  return (
    <div className="mt-2 flex flex-col gap-1.5">
      <label className="flex items-center gap-2 text-[13px] text-text">
        <Checkbox checked={on} onCheckedChange={(v) => onToggle(v === true)} />
        {one ? `${options[0].sentence} for this agent` : "Always allow this for this agent"}
      </label>
      {on && !one ? (
        <fieldset className="flex flex-col gap-1 pl-6">
          <legend className="sr-only">What to always allow</legend>
          {options.map((o) => (
            <label key={o.choice} className="flex items-center gap-2 text-[13px] text-text">
              <input
                type="radio"
                name={`always-${item.id}`}
                value={o.choice}
                checked={choice === o.choice}
                onChange={() => onChoose(o.choice)}
                className="accent-primary"
              />
              {o.sentence}
            </label>
          ))}
        </fieldset>
      ) : null}
    </div>
  );
}
