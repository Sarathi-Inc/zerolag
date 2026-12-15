"use client";

import { useState } from "react";
import { updateUser, type AdminUser, type AdminUserPatch } from "@/lib/data";
import { errorMessage } from "@/lib/api";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { FieldError } from "@/components/studio/field-error";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

const CAP_MAX = 10000;
const CAP_ERROR = `Enter an amount from 0 to ${CAP_MAX.toLocaleString("en-US")} with at most 2 decimals, or leave it blank for the default.`;

/** A limit field: blank is the default (null); otherwise 0 to 10 000 with at most 2 decimals. */
export function parseCap(text: string): { ok: true; value: number | null } | { ok: false } {
  const t = text.trim();
  if (!t) return { ok: true, value: null };
  if (!/^\d+(\.\d{1,2})?$/.test(t)) return { ok: false };
  const n = Number(t);
  return n >= 0 && n <= CAP_MAX ? { ok: true, value: n } : { ok: false };
}

const usd = (s: string) => `$${Number(s).toFixed(2)}`;

export const disableQuestion = (u: Pick<AdminUser, "email">) =>
  `${u.email} will be signed out and can't sign in again until you enable the account. Their agents keep their data.`;

/** Disables the account (after the person confirmed). */
export const disableUser = (u: Pick<AdminUser, "id">, update: typeof updateUser = updateUser) =>
  update(u.id, { disabled: true });

export function UsersTable({
  users,
  isFounder,
  meId,
  onToggleAdmin,
  onEditLimits,
  onDisable,
  onEnable,
}: {
  users: AdminUser[];
  isFounder: boolean;
  /** the signed-in user's id: their own row offers no Admin switch or Disable */
  meId?: string;
  onToggleAdmin: (u: AdminUser, admin: boolean) => void;
  onEditLimits: (u: AdminUser) => void;
  onDisable: (u: AdminUser) => void;
  onEnable: (u: AdminUser) => void;
}) {
  return (
    <ul className="divide-y divide-border">
      {users.map((u) => (
        <li key={u.id} className="flex flex-col gap-3 py-4 lg:flex-row lg:items-center lg:justify-between">
          <div className="min-w-0">
            <p className="flex flex-wrap items-center gap-x-2 text-[15px] text-text">
              <span className="truncate">{u.email}</span>
              <span className="text-[13px] text-muted">{u.disabled ? "Disabled" : "Active"}</span>
            </p>
            <p className="mt-0.5 text-[13px] text-muted tabular-nums">
              Today {usd(u.spent_today_usd)}/{usd(u.daily_cap_usd)} · Month {usd(u.spent_month_usd)}/
              {u.monthly_cap_usd === null ? "—" : usd(u.monthly_cap_usd)}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {u.is_founding_admin ? (
              <span className="text-[13px] font-medium text-text">Founder</span>
            ) : u.id === meId ? (
              <span className="text-[13px] font-medium text-text">You</span>
            ) : (
              <label className="flex items-center gap-2 text-[13px] text-text">
                <Switch checked={u.is_admin} onCheckedChange={(v) => onToggleAdmin(u, v)} aria-label={`Admin: ${u.email}`} />
                Admin
              </label>
            )}
            {isFounder ? (
              <Button variant="secondary" size="sm" onClick={() => onEditLimits(u)}>
                Edit limits
              </Button>
            ) : null}
            {u.is_founding_admin || u.id === meId ? null : u.disabled ? (
              <Button variant="secondary" size="sm" onClick={() => onEnable(u)}>
                Enable
              </Button>
            ) : (
              <Button variant="secondary" size="sm" onClick={() => onDisable(u)}>
                Disable
              </Button>
            )}
          </div>
        </li>
      ))}
    </ul>
  );
}

function LimitsDialog({
  user,
  onClose,
  onSaved,
}: {
  user: AdminUser | null;
  onClose: () => void;
  onSaved: (u: AdminUser) => void;
}) {
  return (
    <Dialog open={!!user} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md">{user ? <LimitsForm key={user.id} user={user} onClose={onClose} onSaved={onSaved} /> : null}</DialogContent>
    </Dialog>
  );
}

function LimitsForm({ user, onClose, onSaved }: { user: AdminUser; onClose: () => void; onSaved: (u: AdminUser) => void }) {
  const [daily, setDaily] = useState(user.daily_cap_is_default ? "" : user.daily_cap_usd);
  const [monthly, setMonthly] = useState(user.monthly_cap_is_default || user.monthly_cap_usd === null ? "" : user.monthly_cap_usd);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    const d = parseCap(daily);
    const m = parseCap(monthly);
    if (!d.ok || !m.ok) return setError(CAP_ERROR);
    setBusy(true);
    setError(null);
    try {
      onSaved(await updateUser(user.id, { daily_cap_usd: d.value, monthly_cap_usd: m.value }));
      onClose();
    } catch (err) {
      setError(errorMessage(err, "Couldn't save the limits — try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="grid gap-4" noValidate>
      <DialogHeader>
        <DialogTitle className="text-xl font-semibold">Limits for {user.email}</DialogTitle>
        <DialogDescription>Amounts are in US dollars. Leave a field blank to use the Zerolag default.</DialogDescription>
      </DialogHeader>
      <div className="grid gap-1.5">
        <label htmlFor="cap-daily" className="text-[13px] font-medium text-text">
          Daily limit
        </label>
        <Input id="cap-daily" inputMode="decimal" value={daily} placeholder="Default" onChange={(e) => setDaily(e.target.value)} />
      </div>
      <div className="grid gap-1.5">
        <label htmlFor="cap-monthly" className="text-[13px] font-medium text-text">
          Monthly limit
        </label>
        <Input id="cap-monthly" inputMode="decimal" value={monthly} placeholder="Default" onChange={(e) => setMonthly(e.target.value)} />
      </div>
      {error ? <FieldError>{error}</FieldError> : null}
      <DialogFooter>
        <Button type="button" variant="secondary" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" disabled={busy}>
          Save limits
        </Button>
      </DialogFooter>
    </form>
  );
}

export function UsersSection({
  users,
  isFounder,
  meId,
  onChange,
}: {
  users: AdminUser[];
  isFounder: boolean;
  meId?: string;
  onChange: (next: AdminUser[]) => void;
}) {
  const [editing, setEditing] = useState<AdminUser | null>(null);
  const [disabling, setDisabling] = useState<AdminUser | null>(null);
  const [error, setError] = useState<string | null>(null);

  const replace = (u: AdminUser) => onChange(users.map((x) => (x.id === u.id ? u : x)));

  async function patch(u: AdminUser, p: AdminUserPatch) {
    setError(null);
    try {
      replace(await updateUser(u.id, p));
    } catch (err) {
      setError(errorMessage(err, "Couldn't save that change — try again."));
    }
  }

  return (
    <div>
      {error ? <FieldError>{error}</FieldError> : null}
      <UsersTable
        users={users}
        isFounder={isFounder}
        meId={meId}
        onToggleAdmin={(u, admin) => void patch(u, { is_admin: admin })}
        onEditLimits={setEditing}
        onDisable={setDisabling}
        onEnable={(u) => void patch(u, { disabled: false })}
      />
      <LimitsDialog user={editing} onClose={() => setEditing(null)} onSaved={replace} />
      <ConfirmDialog
        open={!!disabling}
        onOpenChange={(o) => !o && setDisabling(null)}
        title={disabling ? `Disable ${disabling.email}?` : "Disable account?"}
        description={disabling ? disableQuestion(disabling) : ""}
        confirmLabel="Disable"
        destructive
        onConfirm={async () => {
          if (!disabling) return;
          try {
            replace(await disableUser(disabling));
          } catch (err) {
            setError(errorMessage(err, "Couldn't disable the account — try again."));
          }
        }}
      />
    </div>
  );
}
