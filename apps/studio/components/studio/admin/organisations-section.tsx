"use client";

import { useState } from "react";
import { listOrganisations, makeOrganisationAdmin, updateOrganisation, type AdminOrganisation } from "@/lib/data";
import { errorMessage } from "@/lib/api";
import { FieldError } from "@/components/studio/field-error";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

const TOTAL_MAX = 100000;
const TOTAL_ERROR = `Enter an amount from 0 to ${TOTAL_MAX.toLocaleString("en-US")} with at most 2 decimals, or leave it blank for no limit.`;

/** An organisation total: blank is no limit (null); otherwise 0 to 100 000 with at most 2
 * decimals, sent as the text typed so the amount stays exact. */
/** The organisations list, loaded apart from the rest of the admin page: a failure here is
 *  an error for this section only. */
export async function loadOrganisations(): Promise<{ organisations: AdminOrganisation[] } | { error: string }> {
  try {
    return { organisations: await listOrganisations() };
  } catch (e) {
    return { error: errorMessage(e, "Check your connection and try again.") };
  }
}

export function OrganisationsLoadError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div role="alert" className="flex flex-wrap items-center gap-3">
      <p className="text-[14px] text-muted">{message}</p>
      <Button variant="secondary" size="sm" onClick={onRetry}>
        Retry
      </Button>
    </div>
  );
}

export function parseTotal(text: string): { ok: true; value: string | null } | { ok: false } {
  const t = text.trim();
  if (!t) return { ok: true, value: null };
  if (!/^\d+(\.\d{1,2})?$/.test(t)) return { ok: false };
  return Number(t) <= TOTAL_MAX ? { ok: true, value: t } : { ok: false };
}

const usd = (s: string) => `$${Number(s).toFixed(2)}`;

/** "$3.75 of $20.00" or "$3.75 · No limit". */
export const spendLine = (spent: string, total: string | null) =>
  total === null ? `${usd(spent)} · No limit` : `${usd(spent)} of ${usd(total)}`;

export function OrganisationsTable({
  organisations,
  isFounder,
  onEditTotals,
  onMakeAdmin,
}: {
  organisations: AdminOrganisation[];
  isFounder: boolean;
  onEditTotals: (o: AdminOrganisation) => void;
  onMakeAdmin: (o: AdminOrganisation, userId: string) => void;
}) {
  if (organisations.length === 0) return <p className="text-[13px] text-muted">No organisations yet.</p>;
  return (
    <ul className="divide-y divide-border">
      {organisations.map((o) => (
        <li key={o.id} className="flex flex-col gap-3 py-4 lg:flex-row lg:items-center lg:justify-between">
          <div className="min-w-0">
            <p className="flex flex-wrap items-center gap-x-2 text-[15px] text-text">
              <span className="truncate">{o.name}</span>
              <span className="text-[13px] text-muted">
                {o.members} {o.members === 1 ? "member" : "members"}
              </span>
              {o.no_working_admin ? (
                <span className="rounded-full bg-danger/10 px-2 py-0.5 text-xs font-medium text-danger">No working admin</span>
              ) : null}
            </p>
            <p className="mt-0.5 truncate text-[13px] text-muted">Admins: {o.admins.length ? o.admins.join(", ") : "—"}</p>
            <p className="mt-0.5 text-[13px] text-muted tabular-nums">
              Today {spendLine(o.spent_today, o.daily_cap_usd)} · Month {spendLine(o.spent_this_month, o.monthly_cap_usd)}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {o.no_working_admin ? <MakeAdminPicker org={o} onMakeAdmin={onMakeAdmin} /> : null}
            {isFounder ? (
              <Button variant="secondary" size="sm" onClick={() => onEditTotals(o)}>
                Edit totals
              </Button>
            ) : null}
          </div>
        </li>
      ))}
    </ul>
  );
}

function MakeAdminPicker({
  org,
  onMakeAdmin,
}: {
  org: AdminOrganisation;
  onMakeAdmin: (o: AdminOrganisation, userId: string) => void;
}) {
  const [choice, setChoice] = useState("");
  if (org.enabled_members.length === 0) return <span className="text-[13px] text-muted">No enabled members</span>;
  const id = `make-admin-${org.id}`;
  return (
    <div className="flex items-center gap-2">
      <label htmlFor={id} className="sr-only">
        Make admin of {org.name}
      </label>
      <select
        id={id}
        value={choice}
        onChange={(e) => setChoice(e.target.value)}
        className="rounded-input border border-border bg-bg px-2 py-1.5 text-[13px] text-text"
      >
        <option value="">Choose a member</option>
        {org.enabled_members.map((m) => (
          <option key={m.id} value={m.id}>
            {m.email}
          </option>
        ))}
      </select>
      <Button size="sm" disabled={!choice} onClick={() => choice && onMakeAdmin(org, choice)}>
        Make admin
      </Button>
    </div>
  );
}

function TotalsForm({
  org,
  onClose,
  onSaved,
}: {
  org: AdminOrganisation;
  onClose: () => void;
  onSaved: (o: AdminOrganisation) => void;
}) {
  const [daily, setDaily] = useState(org.daily_cap_usd ?? "");
  const [monthly, setMonthly] = useState(org.monthly_cap_usd ?? "");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    const d = parseTotal(daily);
    const m = parseTotal(monthly);
    if (!d.ok || !m.ok) return setError(TOTAL_ERROR);
    setBusy(true);
    setError(null);
    try {
      onSaved(await updateOrganisation(org.id, { daily_cap_usd: d.value, monthly_cap_usd: m.value }));
      onClose();
    } catch (err) {
      setError(errorMessage(err, "Couldn't save the totals — try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="grid gap-4" noValidate>
      <DialogHeader>
        <DialogTitle className="text-xl font-semibold">Totals for {org.name}</DialogTitle>
        <DialogDescription>
          Amounts are in US dollars, for everyone in the organisation together. Leave a field blank for no limit.
        </DialogDescription>
      </DialogHeader>
      <div className="grid gap-1.5">
        <label htmlFor="org-total-daily" className="text-[13px] font-medium text-text">
          Daily total
        </label>
        <Input id="org-total-daily" inputMode="decimal" value={daily} placeholder="No limit" onChange={(e) => setDaily(e.target.value)} />
      </div>
      <div className="grid gap-1.5">
        <label htmlFor="org-total-monthly" className="text-[13px] font-medium text-text">
          Monthly total
        </label>
        <Input
          id="org-total-monthly"
          inputMode="decimal"
          value={monthly}
          placeholder="No limit"
          onChange={(e) => setMonthly(e.target.value)}
        />
      </div>
      {error ? <FieldError>{error}</FieldError> : null}
      <DialogFooter>
        <Button type="button" variant="secondary" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" disabled={busy}>
          Save totals
        </Button>
      </DialogFooter>
    </form>
  );
}

export function OrganisationsSection({
  organisations,
  isFounder,
  onChange,
}: {
  organisations: AdminOrganisation[];
  isFounder: boolean;
  onChange: (next: AdminOrganisation[]) => void;
}) {
  const [editing, setEditing] = useState<AdminOrganisation | null>(null);
  const [error, setError] = useState<string | null>(null);

  const replace = (o: AdminOrganisation) => onChange(organisations.map((x) => (x.id === o.id ? o : x)));

  async function makeAdmin(o: AdminOrganisation, userId: string) {
    setError(null);
    try {
      replace(await makeOrganisationAdmin(o.id, userId));
    } catch (err) {
      setError(errorMessage(err, "Couldn't make them admin — try again."));
    }
  }

  return (
    <div>
      {error ? <FieldError>{error}</FieldError> : null}
      <OrganisationsTable
        organisations={organisations}
        isFounder={isFounder}
        onEditTotals={setEditing}
        onMakeAdmin={(o, id) => void makeAdmin(o, id)}
      />
      <Dialog open={!!editing} onOpenChange={(o) => !o && setEditing(null)}>
        <DialogContent className="sm:max-w-md">
          {editing ? <TotalsForm key={editing.id} org={editing} onClose={() => setEditing(null)} onSaved={replace} /> : null}
        </DialogContent>
      </Dialog>
    </div>
  );
}
