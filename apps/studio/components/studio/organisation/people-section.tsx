"use client";

import { useState } from "react";
import {
  ROLE_LABELS,
  SHARE_INVALID,
  inviteMember,
  shareHint,
  shareCommit,
  setMemberShare,
  removeAndReload,
  getHandover,
  removeStep,
  type HandoverCandidates,
  setMemberRole,
  withdrawInvite,
  type OrgMember,
  type OrgRole,
  type Organisation,
} from "@/lib/organisation";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { useAct } from "./organisation-view";
import { SECTION_H } from "./name-section";
import { HandoverDialog } from "./handover-dialog";

const SELECT =
  "h-10 rounded-input border border-input bg-surface px-2 text-[14px] text-text focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none";

function RoleSelect({ value, label, onChange, disabled }: { value: OrgRole; label: string; onChange: (r: OrgRole) => void; disabled?: boolean }) {
  return (
    <select aria-label={label} className={SELECT} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value as OrgRole)}>
      <option value="member">{ROLE_LABELS.member}</option>
      <option value="admin">{ROLE_LABELS.admin}</option>
    </select>
  );
}

/** A member's daily share, at most `ceiling`. Saves on Enter or when the field loses focus;
 *  bad or emptied text shows the invalid-share message and is never sent. Only the Default
 *  button clears the share back to the default. A refusal (such as the ceiling's sentence)
 *  shows under the field. */
function ShareField({ m, ceiling, reload }: { m: OrgMember; ceiling: string | undefined; reload: () => Promise<void> }) {
  const current = m.share_is_default ? "" : (m.share_usd ?? "");
  const [value, setValue] = useState(current);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const errorId = `share-error-${m.user_id}`;
  async function save(cap: string | null) {
    setSaving(true);
    try {
      await setMemberShare(m.user_id, cap);
      setError(null);
      await reload();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setSaving(false);
    }
  }
  async function commit() {
    if (saving) return;
    const next = shareCommit(value, m);
    if (next.kind === "invalid") setError(SHARE_INVALID);
    else if (next.kind === "none") setError(null);
    else await save(next.cap);
  }
  return (
    <form
      className="flex flex-col gap-1"
      onSubmit={(e) => {
        e.preventDefault();
        void commit();
      }}
    >
      <div className="flex items-center gap-1.5">
        <span className="text-[13px] text-muted">Share $</span>
        <Input
          aria-label={`Daily share for ${m.email}`}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? errorId : undefined}
          type="text"
          inputMode="decimal"
          autoComplete="off"
          placeholder="Default"
          className="h-10 w-24"
          value={value}
          disabled={saving}
          onChange={(e) => setValue(e.target.value)}
          onBlur={() => void commit()}
        />
        {ceiling ? <span className="text-[13px] text-muted">{shareHint(ceiling)}</span> : null}
        {!m.share_is_default ? (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            aria-label={`Default share for ${m.email}`}
            disabled={saving}
            onClick={() => void save(null)}
          >
            Default
          </Button>
        ) : null}
      </div>
      {error ? (
        <p id={errorId} role="alert" className="text-[13px] text-destructive">
          {error}
        </p>
      ) : null}
    </form>
  );
}

export function PeopleSection({
  org,
  selfId,
  isAdmin,
  reload,
}: {
  org: Organisation;
  selfId: string;
  isAdmin: boolean;
  reload: () => Promise<void>;
}) {
  const { busy, act } = useAct(reload);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<OrgRole>("member");
  const [removing, setRemoving] = useState<OrgMember | null>(null);
  const [giving, setGiving] = useState<{ member: OrgMember; candidates: HandoverCandidates } | null>(null);

  /** Remove offers Hand over first when the person has things shared with the organisation;
   *  if that can't be checked, the error shows and nothing opens. */
  async function startRemove(m: OrgMember) {
    const next = await removeStep(() => getHandover(m.user_id));
    if (next.kind === "handover") setGiving({ member: m, candidates: next.candidates });
    else if (next.kind === "remove") setRemoving(m);
    else toast(next.message);
  }

  async function invite() {
    const ok = await act(() => inviteMember(email.trim(), role));
    if (ok) {
      setEmail("");
      toast(`Invite sent to ${email.trim()}.`);
    }
  }

  return (
    <section aria-labelledby="org-people-h" className="flex flex-col gap-3">
      <h2 id="org-people-h" className={SECTION_H}>
        People
      </h2>
      <ul className="flex flex-col gap-2">
        {org.members.map((m) => (
          <li key={m.user_id} className="flex flex-wrap items-center gap-3 rounded-card border border-border bg-surface px-4 py-2.5">
            <span className="min-w-0 flex-1 truncate text-[15px] text-text">
              {m.email}
              {m.user_id === selfId ? <span className="ml-2 text-[13px] text-muted">You</span> : null}
            </span>
            {isAdmin ? (
              <>
                {m.spent_today !== undefined ? (
                  <span className="text-[13px] text-muted tabular-nums">Today ${m.spent_today}</span>
                ) : null}
                {m.share_usd !== undefined ? (
                  <ShareField
                    key={`${m.share_usd}-${m.share_is_default}`}
                    m={m}
                    ceiling={m.share_ceiling_usd ?? org.budget?.share_ceiling_usd}
                    reload={reload}
                  />
                ) : null}
                <RoleSelect
                  label={`Role for ${m.email}`}
                  value={m.role}
                  disabled={busy}
                  onChange={(r) => void act(() => setMemberRole(m.user_id, r))}
                />
                {m.user_id !== selfId ? (
                  <Button variant="secondary" size="sm" onClick={() => void startRemove(m)}>
                    Remove
                  </Button>
                ) : null}
              </>
            ) : (
              <span className="text-[13px] text-muted">{ROLE_LABELS[m.role]}</span>
            )}
          </li>
        ))}
      </ul>

      {isAdmin ? (
        <>
          <form
            className="mt-2 flex flex-wrap gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (email.trim()) void invite();
            }}
          >
            <Input
              type="email"
              aria-label="Invite by email"
              placeholder="Invite by email"
              className="min-w-[220px] flex-1"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
            <RoleSelect label="Role for the invite" value={role} onChange={setRole} />
            <Button type="submit" disabled={busy || !email.trim()}>
              Invite
            </Button>
          </form>
          {org.invites.length > 0 ? (
            <ul aria-label="Pending invites" className="flex flex-col gap-2">
              {org.invites.map((i) => (
                <li key={i.id} className="flex items-center gap-3 rounded-card border border-dashed border-border px-4 py-2.5">
                  <span className="min-w-0 flex-1 truncate text-[15px] text-muted">
                    {i.email} <span className="text-[13px]">· invited as {ROLE_LABELS[i.role]}</span>
                  </span>
                  <Button variant="secondary" size="sm" disabled={busy} onClick={() => void act(() => withdrawInvite(i.id))}>
                    Withdraw
                  </Button>
                </li>
              ))}
            </ul>
          ) : null}
        </>
      ) : null}

      {giving ? (
        <HandoverDialog
          key={giving.member.user_id}
          open
          onOpenChange={(o) => !o && setGiving(null)}
          org={org}
          giver={giving.member}
          candidates={giving.candidates}
          skipLabel="Remove without handing over"
          onSkip={() => {
            const m = giving.member;
            setGiving(null);
            setRemoving(m);
          }}
          onDone={async () => {
            const m = giving.member;
            await reload();
            setRemoving(m);
          }}
        />
      ) : null}

      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
        title="Remove from organisation?"
        description={`${removing?.email ?? "They"} will move to an organisation of their own. Their things go with them.`}
        confirmLabel="Remove"
        destructive
        onConfirm={async () => {
          if (!removing) return;
          const id = removing.user_id;
          try {
            await removeAndReload(id, reload);
          } catch (e) {
            toast(errorMessage(e));
          }
        }}
      />
    </section>
  );
}
