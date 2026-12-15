"use client";

import { useEffect, useState } from "react";
import { Copy, KeyRound, Plus } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { listEmployees, whenWords, type EmployeeSummary } from "@/lib/employees";
import {
  DELEGATE_WARNING,
  NAME_MAX,
  REVOKE_TOKEN_CONFIRM,
  TOKEN_SHOWN_ONCE,
  canCreate,
  claudeCodeConfig,
  createPersonalToken,
  dateBounds,
  expiryFields,
  expiryWords,
  listPersonalTokens,
  reachWords,
  revokePersonalToken,
  sortTokens,
  type PersonalToken,
} from "@/lib/personal-tokens";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";

async function copyText(text: string, what: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast(`${what} copied`);
  } catch {
    toast(`Couldn't copy the ${what.toLowerCase()} — select it and copy it yourself.`);
  }
}

/** The list of tokens, each with what it reaches, Delegate on or off, expiry, last use, Revoke. */
export function TokenList({
  tokens,
  names,
  busy,
  onRevoke,
}: {
  tokens: PersonalToken[];
  names: Record<string, string>;
  busy: boolean;
  onRevoke: (t: PersonalToken) => void;
}) {
  if (!tokens.length) return <p className="text-muted">No tokens yet. Make one for each of your AI tools.</p>;
  return (
    <ul aria-label="Personal tokens" className="flex flex-col gap-2">
      {sortTokens(tokens).map((t) => (
        <li key={t.id} className="flex flex-wrap items-center justify-between gap-2 rounded-input border border-border px-3 py-2">
          <div className="min-w-0">
            <p className="truncate font-medium">{t.name}</p>
            <p className="text-[13px] text-muted">
              {reachWords(t, names)} · Delegate {t.delegate ? "on" : "off"}
            </p>
            <p className="text-[13px] text-muted">
              {expiryWords(t.expires_at)} · {t.last_used_at ? `Last used ${whenWords(t.last_used_at)}` : "Never used"}
            </p>
          </div>
          <Button variant="tertiary" size="sm" aria-label={`Revoke ${t.name}`} disabled={busy} onClick={() => onRevoke(t)}>
            Revoke
          </Button>
        </li>
      ))}
    </ul>
  );
}

/** A token shown once, in a box to copy from, with the Claude Code config. Never saved anywhere. */
export function NewTokenBox({ name, plaintext, baseUrl, onDone }: { name: string; plaintext: string; baseUrl: string; onDone: () => void }) {
  const config = claudeCodeConfig(baseUrl);
  return (
    <div role="group" aria-label={`Token “${name}”`} className="flex flex-col gap-3 rounded-input border border-border bg-surface-muted p-3">
      <p className="text-[13px] font-medium text-text">Token “{name}”</p>
      <code className="block break-all rounded-input bg-surface px-2 py-1.5 font-mono text-[13px] text-text">{plaintext}</code>
      <p className="text-[13px] text-muted">{TOKEN_SHOWN_ONCE}</p>
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" size="sm" onClick={() => void copyText(plaintext, "Token")}>
          <Copy aria-hidden="true" /> Copy
        </Button>
        <Button variant="tertiary" size="sm" onClick={onDone}>
          Done
        </Button>
      </div>
      <ConfigBox baseUrl={baseUrl} config={config} />
    </div>
  );
}

/** The Claude Code config, with a placeholder where the token goes. */
export function ConfigBox({ baseUrl, config = claudeCodeConfig(baseUrl) }: { baseUrl: string; config?: string }) {
  return (
    <div className="flex flex-col gap-1.5">
      <h3 className="text-[13px] font-semibold text-text">Use it from Claude Code</h3>
      <pre aria-label="Claude Code config" className="overflow-x-auto rounded-input bg-surface p-3 font-mono text-[12px] leading-relaxed">
        {config}
      </pre>
      <div>
        <Button variant="tertiary" size="sm" aria-label="Copy the config" onClick={() => void copyText(config, "Config")}>
          <Copy aria-hidden="true" /> Copy
        </Button>
      </div>
      <p className="text-[13px] text-muted">Put your token in place of &lt;your token&gt;.</p>
    </div>
  );
}

export interface CreateFormProps {
  employees: EmployeeSummary[];
  busy: boolean;
  onCreate: (body: Parameters<typeof createPersonalToken>[0]) => void;
}

/** Name, which employees, the Delegate switch and when it expires. */
export function CreateTokenForm({ employees, busy, onCreate }: CreateFormProps) {
  const [name, setName] = useState("");
  const [all, setAll] = useState(true);
  const [chosen, setChosen] = useState<string[]>([]);
  const [delegate, setDelegate] = useState(false);
  const [expiry, setExpiry] = useState<"30" | "90" | "date">("90");
  const [date, setDate] = useState("");
  const ready = canCreate({ name, all, chosen, delegate, expiry, date });
  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!ready || busy) return;
        onCreate({
          name: name.trim(),
          all_employees: all,
          employee_ids: all ? [] : chosen,
          delegate,
          ...expiryFields(expiry, date),
        });
      }}
    >
      <Input
        aria-label="Token name"
        placeholder="Name it, such as Claude Code"
        maxLength={NAME_MAX}
        value={name}
        onChange={(e) => setName(e.target.value)}
        className="max-w-72"
      />
      <fieldset className="flex flex-col gap-1.5">
        <legend className="text-[13px] font-semibold text-text">Reaches</legend>
        <label className="flex items-center gap-2 text-[15px]">
          <input type="radio" name="reach" checked={all} onChange={() => setAll(true)} /> All AI employees
        </label>
        <label className="flex items-center gap-2 text-[15px]">
          <input type="radio" name="reach" checked={!all} onChange={() => setAll(false)} /> Choose AI employees
        </label>
        {!all ? (
          employees.length ? (
            <ul aria-label="AI employees" className="ml-6 flex flex-col gap-1">
              {employees.map((e) => (
                <li key={e.id}>
                  <label className="flex items-center gap-2 text-[15px]">
                    <input
                      type="checkbox"
                      checked={chosen.includes(e.id)}
                      onChange={(ev) => setChosen((c) => (ev.target.checked ? [...c, e.id] : c.filter((x) => x !== e.id)))}
                    />
                    {e.name}
                  </label>
                </li>
              ))}
            </ul>
          ) : (
            <p className="ml-6 text-[13px] text-muted">You have no AI employees yet.</p>
          )
        ) : null}
      </fieldset>
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <label htmlFor="token-delegate" className="text-[15px] font-medium text-text">
            Delegate
          </label>
          <p id="token-delegate-d" className="text-[13px] text-muted">
            {DELEGATE_WARNING}
          </p>
        </div>
        <Switch id="token-delegate" aria-describedby="token-delegate-d" checked={delegate} onCheckedChange={(v) => setDelegate(v === true)} className="mt-1" />
      </div>
      <fieldset className="flex flex-col gap-1.5">
        <legend className="text-[13px] font-semibold text-text">Expires</legend>
        {(
          [
            ["30", "In 30 days"],
            ["90", "In 90 days"],
            ["date", "On a date"],
          ] as const
        ).map(([v, label]) => (
          <label key={v} className="flex items-center gap-2 text-[15px]">
            <input type="radio" name="expiry" checked={expiry === v} onChange={() => setExpiry(v)} /> {label}
          </label>
        ))}
        {expiry === "date" ? (
          <Input aria-label="Expiry date" type="date" {...dateBounds()} value={date} onChange={(e) => setDate(e.target.value)} className="max-w-48" />
        ) : null}
      </fieldset>
      <div>
        <Button type="submit" variant="secondary" disabled={busy || !ready}>
          <KeyRound aria-hidden="true" /> Create token
        </Button>
      </div>
    </form>
  );
}

/** Loads the owner's tokens and employees; handles create and revoke. */
export function PersonalAccess() {
  const [tokens, setTokens] = useState<PersonalToken[] | null>(null);
  const [baseUrl, setBaseUrl] = useState("");
  const [employees, setEmployees] = useState<EmployeeSummary[]>([]);
  const [failed, setFailed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [creating, setCreating] = useState(false);
  const [fresh, setFresh] = useState<{ name: string; plaintext: string } | null>(null);
  const [revoking, setRevoking] = useState<PersonalToken | null>(null);

  useEffect(() => {
    let live = true;
    listPersonalTokens().then(
      (p) => {
        if (!live) return;
        setTokens(p.tokens);
        setBaseUrl(p.base_url);
      },
      (e) => live && setFailed(errorMessage(e, "Couldn't load your tokens — try again.")),
    );
    // The picker and the names are a nicety: the page works without them.
    listEmployees().then(
      (l) => live && setEmployees(l),
      () => {},
    );
    return () => {
      live = false;
    };
  }, []);

  const names = Object.fromEntries(employees.map((e) => [e.id, e.name]));
  const reload = async () => setTokens((await listPersonalTokens()).tokens);

  if (failed) return <p className="text-muted">{failed}</p>;
  if (!tokens) return <Skeleton className="h-28 w-full" />;
  return (
    <div className="flex flex-col gap-6">
      <TokenList tokens={tokens} names={names} busy={busy} onRevoke={setRevoking} />
      {fresh ? (
        <NewTokenBox name={fresh.name} plaintext={fresh.plaintext} baseUrl={baseUrl} onDone={() => setFresh(null)} />
      ) : creating ? (
        <CreateTokenForm
          employees={employees}
          busy={busy}
          onCreate={(body) => {
            setBusy(true);
            createPersonalToken(body)
              .then(async (r) => {
                setFresh({ name: r.token.name, plaintext: r.plaintext });
                setCreating(false);
                await reload().catch(() => {});
              })
              .catch((e) => toast(errorMessage(e, "Couldn't create the token — try again.")))
              .finally(() => setBusy(false));
          }}
        />
      ) : (
        <div>
          <Button variant="secondary" onClick={() => setCreating(true)}>
            <Plus aria-hidden="true" /> Create token
          </Button>
        </div>
      )}
      {!fresh && baseUrl ? <ConfigBox baseUrl={baseUrl} /> : null}
      <ConfirmDialog
        open={!!revoking}
        onOpenChange={(o) => !o && setRevoking(null)}
        title="Revoke this token"
        description={REVOKE_TOKEN_CONFIRM}
        confirmLabel="Revoke"
        destructive
        onConfirm={async () => {
          if (revoking) {
            try {
              await revokePersonalToken(revoking.id);
              await reload();
            } catch (e) {
              toast(errorMessage(e, "Couldn't revoke it — try again."));
            }
          }
          setRevoking(null);
        }}
      />
    </div>
  );
}
