"use client";

import { useCallback, useEffect, useState } from "react";
import { Copy, Link2 } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  audienceOptions,
  cancelInviteLink,
  createInviteLink,
  currentAudience,
  getShares,
  getSharing,
  knowledgeLine,
  LEVEL_LINE,
  needsConfirm,
  setShareAudience,
  parseAllowance,
  removeCollaborator,
  setHelperAllowance,
  SHARE_NOTE,
  shareDescription,
  type AudienceValue,
  type Collaborator,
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

/** "Expires 22 Dec 2026". */
export function expiresText(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return `Expires ${d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" })}`;
}

export interface SharePanelProps {
  /** null while it loads */
  sharing: Sharing | null;
  /** the link just made: its address is shown only now */
  newUrl: string | null;
  busy: boolean;
  error: string | null;
  onCreate: () => void;
  onCopy: (url: string) => void;
  onRemove: (c: Collaborator) => void;
  onCancelLink: (linkId: string) => void;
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

/** The Share dialog's body: make a link, the people helping, and the links nobody used yet. */
export function SharePanel(p: SharePanelProps) {
  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-col gap-2">
        <p className="text-[13px] text-muted">{SHARE_NOTE}</p>
        {p.newUrl ? (
          <div className="flex items-center gap-2">
            <Input readOnly aria-label="Invite link" value={p.newUrl} onFocus={(e) => e.currentTarget.select()} className="font-mono text-[13px]" />
            <Button variant="secondary" onClick={() => p.onCopy(p.newUrl as string)}>
              <Copy aria-hidden="true" /> Copy
            </Button>
          </div>
        ) : null}
        <div>
          <Button disabled={p.busy} onClick={p.onCreate}>
            <Link2 aria-hidden="true" /> Create invite link
          </Button>
        </div>
        {p.error ? <FieldError id="share-error">{p.error}</FieldError> : null}
      </div>

      <section aria-labelledby="collab-h" className="flex flex-col gap-2">
        <h3 id="collab-h" className="text-[15px] font-semibold text-text">
          Collaborators
        </h3>
        {!p.sharing ? (
          <Skeleton className="h-12 rounded-card" />
        ) : p.sharing.collaborators.length === 0 ? (
          <p className="text-[13px] text-muted">No collaborators yet.</p>
        ) : (
          <ul aria-label="Collaborators" className="divide-y divide-border rounded-card border border-border">
            {p.sharing.collaborators.map((c) => (
              <li key={c.userId} className="flex items-center gap-3 px-3 py-2">
                <span className="min-w-0 flex-1 truncate text-[14px] text-text">{c.email}</span>
                <Button variant="tertiary" size="sm" disabled={p.busy} aria-label={`Remove ${c.email}`} onClick={() => p.onRemove(c)}>
                  Remove
                </Button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <AllowanceField {...p} />

      {p.sharing && p.sharing.links.length > 0 ? (
        <section aria-labelledby="links-h" className="flex flex-col gap-2">
          <h3 id="links-h" className="text-[15px] font-semibold text-text">
            Open invite links
          </h3>
          <ul aria-label="Open invite links" className="divide-y divide-border rounded-card border border-border">
            {p.sharing.links.map((l) => (
              <li key={l.id} className="flex items-center gap-3 px-3 py-2">
                <span className="min-w-0 flex-1 truncate text-[14px] text-muted">{expiresText(l.expiresAt)}</span>
                <Button variant="tertiary" size="sm" disabled={p.busy} onClick={() => p.onCancelLink(l.id)}>
                  Cancel
                </Button>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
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
}

/** Who in the organisation may use this AI employee: only you, everyone, or one department. One
 *  audience at a time; people it reaches use it on their own apps. */
export function AudiencePanel(p: AudiencePanelProps) {
  const knowledge = p.shares ? knowledgeLine(p.shares.knowledge, p.shares.ownDocuments) : null;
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
      <p className="text-[13px] text-muted">{LEVEL_LINE}</p>
      {knowledge ? <p className="text-[13px] text-muted">{knowledge}</p> : null}
      {p.error ? <FieldError id="audience-error">{p.error}</FieldError> : null}
    </section>
  );
}

/** The organisation part of the Share dialog (AI employees): loads who it reaches, changes it,
 *  and asks first before it reaches more people. */
function Audience({ projectId, open }: { projectId: string; open: boolean }) {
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
      (e) => live && setError(errorMessage(e, "Zerolag couldn't load who can use this AI employee — try again.")),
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
        onChoose={(next) => (needsConfirm(value, next) ? setAsking(next) : void choose(next))}
      />
      <ConfirmDialog
        open={asking !== null}
        onOpenChange={(o) => !o && setAsking(null)}
        title={label ? `Share with ${label}?` : ""}
        description={(shares && knowledgeLine(shares.knowledge, shares.ownDocuments)) || LEVEL_LINE}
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

/** Share one agent: the owner invites collaborators by link, and removes them. An AI employee
 *  can also be shared with the owner's organisation or one department, for use. */
export function ShareDialog({
  projectId,
  title,
  open,
  onOpenChange,
  employee = false,
}: {
  projectId: string;
  title: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** an AI employee: collaborators test it in helper mode */
  employee?: boolean;
}) {
  const [sharing, setSharing] = useState<Sharing | null>(null);
  const [newUrl, setNewUrl] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [removing, setRemoving] = useState<Collaborator | null>(null);
  const [allowance, setAllowance] = useState("");
  const [allowanceError, setAllowanceError] = useState<string | null>(null);

  // the field shows a set allowance; the default stays blank (it is the placeholder)
  const show = useCallback((s: Sharing) => {
    setSharing(s);
    setAllowance(s.helperAllowanceIsDefault ? "" : s.helperAllowanceUsd);
  }, []);

  const load = useCallback(
    () =>
      getSharing(projectId).then(show, (e) => setError(errorMessage(e, "Zerolag couldn't load who this agent is shared with — try again."))),
    [projectId, show],
  );

  useEffect(() => {
    if (!open) return;
    let live = true;
    getSharing(projectId).then(
      (s) => live && show(s),
      (e) => live && setError(errorMessage(e, "Zerolag couldn't load who this agent is shared with — try again.")),
    );
    return () => {
      live = false;
    };
  }, [open, projectId, show]);

  async function run(call: () => Promise<unknown>, fallback: string) {
    setBusy(true);
    setError(null);
    try {
      await call();
    } catch (e) {
      setError(errorMessage(e, fallback));
    } finally {
      setBusy(false);
    }
    await load();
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

  async function copy(url: string) {
    try {
      await navigator.clipboard.writeText(url);
      toast("Link copied");
    } catch {
      toast("Couldn't copy the link. Select it and copy it yourself.");
    }
  }

  return (
    <>
      <Dialog
        open={open}
        onOpenChange={(o) => {
          if (!o) {
            setNewUrl(null);
            setError(null);
            setAllowanceError(null);
          }
          onOpenChange(o);
        }}
      >
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle className="text-xl font-semibold">Share {title}</DialogTitle>
            <DialogDescription>{shareDescription(employee)}</DialogDescription>
          </DialogHeader>
          {employee ? <Audience projectId={projectId} open={open} /> : null}
          <SharePanel
            sharing={sharing}
            newUrl={newUrl}
            busy={busy}
            error={error}
            onCreate={() =>
              void run(async () => setNewUrl((await createInviteLink(projectId)).url), "Zerolag couldn't create the link — try again.")
            }
            onCopy={(url) => void copy(url)}
            onRemove={setRemoving}
            onCancelLink={(id) => void run(() => cancelInviteLink(projectId, id), "Zerolag couldn't cancel the link — try again.")}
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
        description="They lose access to this agent. You can invite them again later."
        confirmLabel="Remove"
        destructive
        onConfirm={async () => {
          if (!removing) return;
          const who = removing;
          await run(() => removeCollaborator(projectId, who.userId), "Zerolag couldn't remove them — try again.");
        }}
      />
    </>
  );
}
