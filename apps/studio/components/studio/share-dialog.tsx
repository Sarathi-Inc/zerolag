"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  audienceOptions,
  addCoeditor,
  currentAudience,
  COEDITOR_LEFT,
  COEDITOR_LINE,
  COEDITOR_PLACEHOLDER,
  COEDITORS_TITLE,
  getCoeditors,
  getShares,
  getSharing,
  knowledgeLine,
  levelLine,
  needsConfirm,
  setShareAudience,
  parseAllowance,
  removeCollaborator,
  setHelperAllowance,
  NO_COEDITORS,
  OUTSIDE_TITLE,
  outsideNote,
  removeCoeditor,
  shareDescription,
  type AudienceValue,
  type Coeditors,
  type Shares,
  type Sharing,
} from "@/lib/data";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { FieldError } from "@/components/studio/field-error";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";

export interface SharePanelProps {
  /** null while it loads */
  coeditors: Coeditors | null;
  /** the helper allowance's numbers; null while they load */
  sharing: Sharing | null;
  /** the add field's text */
  email: string;
  busy: boolean;
  error: string | null;
  employee?: boolean;
  onEmail: (text: string) => void;
  onAdd: () => void;
  onRemoveCoeditor: (c: Coeditors["coeditors"][number]) => void;
  /** removes a collaborator from outside the organisation */
  onRemove: (c: Coeditors["outside"][number]) => void;
  /** the allowance field's text: blank means the default */
  allowance: string;
  allowanceError: string | null;
  onAllowance: (text: string) => void;
  onSaveAllowance: () => void;
}

/** The daily helper allowance: blank is the default (shown as the placeholder), and what helpers
 *  spent on this agent today. */
function AllowanceField(p: SharePanelProps) {
  if (!p.sharing) return null;
  const s = p.sharing;
  return (
    <section aria-labelledby="allow-h" className="flex flex-col gap-2">
      <h3 id="allow-h" className="text-[15px] font-semibold text-text">
        <label htmlFor="helper-allowance">Daily helper allowance</label>
      </h3>
      <p className="text-[13px] text-muted">
        What collaborators may spend on this agent each day, in US dollars. Leave it blank for the default.
      </p>
      <form
        className="flex items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          p.onSaveAllowance();
        }}
      >
        <Input
          id="helper-allowance"
          inputMode="decimal"
          placeholder={`$${s.helperAllowanceDefaultUsd}`}
          value={p.allowance}
          onChange={(e) => p.onAllowance(e.target.value)}
          aria-invalid={p.allowanceError ? true : undefined}
          aria-describedby={p.allowanceError ? "allowance-error" : undefined}
          className="max-w-[160px]"
        />
        <Button type="submit" variant="secondary" disabled={p.busy}>
          Save
        </Button>
      </form>
      {p.allowanceError ? <FieldError id="allowance-error">{p.allowanceError}</FieldError> : null}
      <p className="text-[13px] text-muted">{`Helpers spent $${s.helpersSpentTodayUsd} today.`}</p>
    </section>
  );
}

/** The Share dialog's body: co-editors from the organisation, then any collaborators from
 *  outside it (with the helper allowance that still applies to them). */
export function SharePanel(p: SharePanelProps) {
  const outside = p.coeditors?.outside ?? [];
  return (
    <div className="flex flex-col gap-5">
      <section aria-labelledby="coed-h" className="flex flex-col gap-2">
        <h3 id="coed-h" className="text-[15px] font-semibold text-text">
          {COEDITORS_TITLE}
        </h3>
        <p className="text-[13px] text-muted">{COEDITOR_LINE}</p>
        <form
          className="flex items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            p.onAdd();
          }}
        >
          <Input
            type="email"
            aria-label={COEDITOR_PLACEHOLDER}
            placeholder={COEDITOR_PLACEHOLDER}
            value={p.email}
            onChange={(e) => p.onEmail(e.target.value)}
            aria-describedby={p.error ? "share-error" : undefined}
            aria-invalid={p.error ? true : undefined}
          />
          <Button type="submit" disabled={p.busy || p.email.trim() === ""}>
            Add
          </Button>
        </form>
        {p.error ? <FieldError id="share-error">{p.error}</FieldError> : null}
        {!p.coeditors ? (
          <Skeleton className="h-12 rounded-card" />
        ) : p.coeditors.coeditors.length === 0 ? (
          <p className="text-[13px] text-muted">{NO_COEDITORS}</p>
        ) : (
          <ul aria-label={COEDITORS_TITLE} className="divide-y divide-border rounded-card border border-border">
            {p.coeditors.coeditors.map((c) => (
              <li key={c.share_id} className="flex items-center gap-3 px-3 py-2">
                <span className="min-w-0 flex-1 truncate text-[14px] text-text">{c.email}</span>
                {c.live ? null : <span className="text-[12.5px] text-muted">{COEDITOR_LEFT}</span>}
                <Button variant="tertiary" size="sm" disabled={p.busy} aria-label={`Remove ${c.email}`} onClick={() => p.onRemoveCoeditor(c)}>
                  Remove
                </Button>
              </li>
            ))}
          </ul>
        )}
      </section>

      {outside.length > 0 ? (
        <section aria-labelledby="outside-h" className="flex flex-col gap-2">
          <h3 id="outside-h" className="text-[15px] font-semibold text-text">
            {OUTSIDE_TITLE}
          </h3>
          <p className="text-[13px] text-muted">{outsideNote(!!p.employee)}</p>
          <ul aria-label={OUTSIDE_TITLE} className="divide-y divide-border rounded-card border border-border">
            {outside.map((c) => (
              <li key={c.user_id} className="flex items-center gap-3 px-3 py-2">
                <span className="min-w-0 flex-1 truncate text-[14px] text-text">{c.email}</span>
                <Button variant="tertiary" size="sm" disabled={p.busy} aria-label={`Remove ${c.email}`} onClick={() => p.onRemove(c)}>
                  Remove
                </Button>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {outside.length > 0 ? <AllowanceField {...p} /> : null}
    </div>
  );
}

export interface AudiencePanelProps {
  /** null while it loads */
  shares: Shares | null;
  /** the audience it is shared with now */
  value: AudienceValue;
  busy: boolean;
  error: string | null;
  onChoose: (v: AudienceValue) => void;
  /** false for a chat or io agent: people it reaches try it on its Try page */
  employee?: boolean;
}

/** Who in the organisation may use this AI employee (or try this agent): only you, everyone, or
 *  one department. One audience at a time; people it reaches use it on their own apps. */
export function AudiencePanel(p: AudiencePanelProps) {
  const employee = p.employee ?? true;
  const knowledge = p.shares
    ? knowledgeLine(p.shares.knowledge, p.shares.ownDocuments, p.shares.knowledgeLevels, p.value, employee)
    : null;
  return (
    <section aria-labelledby="audience-h" className="flex flex-col gap-2">
      <h3 id="audience-h" className="text-[15px] font-semibold text-text">
        Who can use it
      </h3>
      {!p.shares ? (
        <Skeleton className="h-20 rounded-card" />
      ) : (
        <RadioGroup aria-labelledby="audience-h" value={p.value} onValueChange={p.onChoose} disabled={p.busy} className="gap-2.5">
          {audienceOptions(p.shares).map((o) => (
            <label key={o.value} className="flex cursor-pointer items-center gap-2.5 text-[14px] text-text">
              <RadioGroupItem value={o.value} />
              {o.label}
            </label>
          ))}
        </RadioGroup>
      )}
      <p className="text-[13px] text-muted">{levelLine(employee)}</p>
      {knowledge ? <p className="text-[13px] text-muted">{knowledge}</p> : null}
      {p.error ? <FieldError id="audience-error">{p.error}</FieldError> : null}
    </section>
  );
}

/** The organisation part of the Share dialog (AI employees, and built chat or io agents): loads
 *  who it reaches, changes it, and asks first before it reaches more people. */
function Audience({ projectId, open, employee }: { projectId: string; open: boolean; employee: boolean }) {
  const [shares, setShares] = useState<Shares | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [asking, setAsking] = useState<AudienceValue | null>(null);
  const value = shares ? currentAudience(shares) : "only_me";

  useEffect(() => {
    if (!open) return;
    let live = true;
    getShares(projectId).then(
      (s) => live && setShares(s),
      (e) => live && setError(errorMessage(e, "Zerolag couldn't load who can use it — try again.")),
    );
    return () => {
      live = false;
    };
  }, [open, projectId]);

  async function choose(next: AudienceValue) {
    setBusy(true);
    setError(null);
    try {
      setShares(await setShareAudience(projectId, next));
      toast(next === "only_me" ? "Only you can use it now" : "Shared");
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't change who can use it — try again."));
    } finally {
      setBusy(false);
    }
  }

  const label = asking && shares ? audienceOptions(shares).find((o) => o.value === asking)?.label : null;
  return (
    <>
      <AudiencePanel
        shares={shares}
        value={value}
        busy={busy}
        error={error}
        employee={employee}
        onChoose={(next) => (needsConfirm(value, next) ? setAsking(next) : void choose(next))}
      />
      <ConfirmDialog
        open={asking !== null}
        onOpenChange={(o) => !o && setAsking(null)}
        title={label ? `Share with ${label}?` : ""}
        description={
          (shares && knowledgeLine(shares.knowledge, shares.ownDocuments, shares.knowledgeLevels, asking ?? value, employee)) ||
          levelLine(employee)
        }
        confirmLabel="Share"
        onConfirm={async () => {
          const next = asking;
          setAsking(null);
          if (next) await choose(next);
        }}
      />
    </>
  );
}

type Outside = Coeditors["outside"][number];
type Coeditor = Coeditors["coeditors"][number];

/** Share one agent: the owner adds colleagues as co-editors and removes them; collaborators from
 *  outside the organisation stay until removed. An AI employee can also be shared with the
 *  owner's organisation or one department, for use. */
export function ShareDialog({
  projectId,
  title,
  open,
  onOpenChange,
  employee = false,
  usable = false,
}: {
  projectId: string;
  title: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** an AI employee: outside collaborators test it in helper mode */
  employee?: boolean;
  /** a built chat or io agent: it can also be shared with the organisation, to try */
  usable?: boolean;
}) {
  const [coeditors, setCoeditors] = useState<Coeditors | null>(null);
  const [sharing, setSharing] = useState<Sharing | null>(null);
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [removing, setRemoving] = useState<{ email: string; remove: () => Promise<unknown> } | null>(null);
  const [allowance, setAllowance] = useState("");
  const [allowanceError, setAllowanceError] = useState<string | null>(null);

  // the field shows a set allowance; the default stays blank (it is the placeholder)
  const show = useCallback((s: Sharing) => {
    setSharing(s);
    setAllowance(s.helperAllowanceIsDefault ? "" : s.helperAllowanceUsd);
  }, []);

  const loadError = "Zerolag couldn't load who this agent is shared with — try again.";
  const load = useCallback(
    () =>
      Promise.all([getCoeditors(projectId), getSharing(projectId)]).then(
        ([c, s]) => {
          setCoeditors(c);
          show(s);
        },
        (e) => setError(errorMessage(e, loadError)),
      ),
    [projectId, show],
  );

  useEffect(() => {
    if (!open) return;
    let live = true;
    Promise.all([getCoeditors(projectId), getSharing(projectId)]).then(
      ([c, s]) => {
        if (!live) return;
        setCoeditors(c);
        show(s);
      },
      (e) => live && setError(errorMessage(e, loadError)),
    );
    return () => {
      live = false;
    };
  }, [open, projectId, show]);

  async function run(call: () => Promise<unknown>, fallback: string): Promise<boolean> {
    setBusy(true);
    setError(null);
    let ok = true;
    try {
      await call();
    } catch (e) {
      ok = false;
      setError(errorMessage(e, fallback));
    } finally {
      setBusy(false);
    }
    await load();
    return ok;
  }

  async function add() {
    const who = email.trim();
    if (!who) return;
    if (await run(() => addCoeditor(projectId, who), "Zerolag couldn't add them — try again.")) setEmail("");
  }

  async function saveAllowance() {
    const parsed = parseAllowance(allowance);
    if ("error" in parsed) return setAllowanceError(parsed.error);
    setAllowanceError(null);
    setBusy(true);
    try {
      show(await setHelperAllowance(projectId, parsed.value));
      toast("Allowance saved");
    } catch (e) {
      setAllowanceError(errorMessage(e, "Zerolag couldn't save the allowance — try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Dialog
        open={open}
        onOpenChange={(o) => {
          if (!o) {
            setError(null);
            setAllowanceError(null);
          }
          onOpenChange(o);
        }}
      >
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle className="text-xl font-semibold">Share {title}</DialogTitle>
            <DialogDescription>{shareDescription(employee, usable)}</DialogDescription>
          </DialogHeader>
          {employee || usable ? <Audience projectId={projectId} open={open} employee={employee} /> : null}
          <SharePanel
            coeditors={coeditors}
            sharing={sharing}
            email={email}
            busy={busy}
            error={error}
            employee={employee}
            onEmail={(t) => {
              setEmail(t);
              setError(null);
            }}
            onAdd={() => void add()}
            onRemoveCoeditor={(c: Coeditor) => setRemoving({ email: c.email, remove: () => removeCoeditor(projectId, c.share_id) })}
            onRemove={(c: Outside) => setRemoving({ email: c.email, remove: () => removeCollaborator(projectId, c.user_id) })}
            allowance={allowance}
            allowanceError={allowanceError}
            onAllowance={(t) => {
              setAllowance(t);
              setAllowanceError(null);
            }}
            onSaveAllowance={() => void saveAllowance()}
          />
        </DialogContent>
      </Dialog>
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
        title={removing ? `Remove ${removing.email}?` : ""}
        description="They lose access to this agent. You can add them again later."
        confirmLabel="Remove"
        destructive
        onConfirm={async () => {
          if (!removing) return;
          const who = removing;
          await run(who.remove, "Zerolag couldn't remove them — try again.");
        }}
      />
    </>
  );
}
