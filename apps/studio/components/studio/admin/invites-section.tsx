"use client";

import { useState } from "react";
import { addInvite, removeInvite, type AdminInvite } from "@/lib/data";
import { errorMessage } from "@/lib/api";
import { validateEmail } from "@/components/studio/auth-fields";
import { FieldError } from "@/components/studio/field-error";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

const day = (iso: string) => new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });

export function InvitesTable({ invites, onRemove }: { invites: AdminInvite[]; onRemove: (i: AdminInvite) => void }) {
  if (invites.length === 0) return <p className="py-3 text-[15px] text-muted">No invites yet.</p>;
  return (
    <ul className="divide-y divide-border">
      {invites.map((i) => (
        <li key={i.email} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 py-3">
          <div className="min-w-0">
            <p className="truncate text-[15px] text-text">{i.email}</p>
            <p className="text-[13px] text-muted">
              Invited {day(i.invited_at)}
              {i.invited_by ? ` by ${i.invited_by}` : ""} · {i.signed_up ? "signed up" : "not yet"}
            </p>
          </div>
          <Button variant="tertiary" size="sm" onClick={() => onRemove(i)}>
            Remove
          </Button>
        </li>
      ))}
    </ul>
  );
}

export function InvitesSection({ invites, onChange }: { invites: AdminInvite[]; onChange: (next: AdminInvite[]) => void }) {
  const [email, setEmail] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [removeError, setRemoveError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    const bad = validateEmail(email);
    if (bad) return setError(bad);
    setBusy(true);
    setError(null);
    try {
      const inv = await addInvite(email.trim());
      onChange([inv, ...invites.filter((i) => i.email !== inv.email)]);
      setEmail("");
    } catch (err) {
      setError(errorMessage(err, "Couldn't add the invite — try again."));
    } finally {
      setBusy(false);
    }
  }

  async function remove(i: AdminInvite) {
    setRemoveError(null);
    try {
      await removeInvite(i.email);
      onChange(invites.filter((x) => x.email !== i.email));
    } catch (err) {
      setRemoveError(errorMessage(err, "Couldn't remove the invite — try again."));
    }
  }

  return (
    <div>
      <form onSubmit={submit} className="flex flex-col gap-2 sm:flex-row" noValidate>
        <Input
          type="email"
          aria-label="Email to invite"
          placeholder="name@company.com"
          value={email}
          autoComplete="off"
          onChange={(e) => {
            setEmail(e.target.value);
            setError(null);
          }}
          aria-invalid={!!error}
          aria-describedby={error ? "invite-error" : undefined}
        />
        <Button type="submit" disabled={busy || !email.trim()}>
          Invite
        </Button>
      </form>
      {error ? (
        <div className="mt-2">
          <FieldError id="invite-error">{error}</FieldError>
        </div>
      ) : null}
      {removeError ? (
        <div className="mt-2">
          <FieldError>{removeError}</FieldError>
        </div>
      ) : null}
      <div className="mt-3">
        <InvitesTable invites={invites} onRemove={remove} />
      </div>
    </div>
  );
}
