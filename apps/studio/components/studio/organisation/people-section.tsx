"use client";

import { useState } from "react";
import {
  ROLE_LABELS,
  inviteMember,
  removeMember,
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
          <li key={m.user_id} className="flex items-center gap-3 rounded-card border border-border bg-surface px-4 py-2.5">
            <span className="min-w-0 flex-1 truncate text-[15px] text-text">
              {m.email}
              {m.user_id === selfId ? <span className="ml-2 text-[13px] text-muted">You</span> : null}
            </span>
            {isAdmin ? (
              <>
                <RoleSelect
                  label={`Role for ${m.email}`}
                  value={m.role}
                  disabled={busy}
                  onChange={(r) => void act(() => setMemberRole(m.user_id, r))}
                />
                {m.user_id !== selfId ? (
                  <Button variant="secondary" size="sm" onClick={() => setRemoving(m)}>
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
            await removeMember(id);
            await reload();
          } catch (e) {
            toast(errorMessage(e));
          }
        }}
      />
    </section>
  );
}
