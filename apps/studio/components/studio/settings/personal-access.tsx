"use client";

import { useEffect, useState } from "react";
import { Copy, KeyRound, Plus } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { whenWords } from "@/lib/employees";
import { listProjects } from "@/lib/data/agents";
import { ALL_AGENTS_REACH } from "@/lib/data/sharing";
import { getUsageToday } from "@/lib/data/usage";
import type { ProjectSummary } from "@/lib/data/types";
import {
  APPROVE_NEEDS_USE,
  NAME_MAX,
  OFFERED_PERMISSIONS,
  REVOKE_TOKEN_CONFIRM,
  RISKY_OFF_WARNING,
  TOKEN_SHOWN_ONCE,
  approveWithoutUse,
  canCreate,
  defaultCap,
  capWords,
  claudeCodeConfig,
  curlExample,
  createPersonalToken,
  dateBounds,
  expiryWords,
  listPersonalTokens,
  listTokenEvents,
  needsReach,
  permissionWords,
  reachWords,
  revokePersonalToken,
  sortTokens,
  tokenBody,
  type Permission,
  type PersonalToken,
  type TokenEvent,
} from "@/lib/personal-tokens";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";

async function copyText(text: string, what: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast(`${what} copied`);
  } catch {
    toast(`Couldn't copy the ${what.toLowerCase()} — select it and copy it yourself.`);
  }
}

/** The list of tokens: permissions, reach, daily cap, expiry, last use, Activity and Revoke. */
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
        <li key={t.id} className="flex flex-col gap-2 rounded-input border border-border px-3 py-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="min-w-0">
              <p className="truncate font-medium">{t.name}</p>
              <p className="text-[13px] text-muted">{permissionWords(t.permissions)}</p>
              {t.requested_by ? <p className="text-[13px] text-muted">Requested by {t.requested_by}</p> : null}
              <p className="text-[13px] text-muted">
                {reachWords(t, names)} · {capWords(t.daily_cap_usd)}
              </p>
              <p className="text-[13px] text-muted">
                {expiryWords(t.expires_at)} · {t.last_used_at ? `Last used ${whenWords(t.last_used_at)}` : "Never used"}
              </p>
            </div>
            <Button variant="tertiary" size="sm" aria-label={`Revoke ${t.name}`} disabled={busy} onClick={() => onRevoke(t)}>
              Revoke
            </Button>
          </div>
          <TokenActivity tokenId={t.id} />
        </li>
      ))}
    </ul>
  );
}

/** A token's recent calls, loaded when the disclosure opens; 50 at a time. */
export function TokenActivity({ tokenId }: { tokenId: string }) {
  const [events, setEvents] = useState<TokenEvent[] | null>(null);
  const [next, setNext] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [loading, setLoading] = useState(false);
  const load = (cursor?: string | null) => {
    setLoading(true);
    setFailed(false);
    listTokenEvents(tokenId, cursor)
      .then((p) => {
        setEvents((e) => [...(cursor ? (e ?? []) : []), ...p.events]);
        setNext(p.next_cursor);
      })
      .catch(() => setFailed(true))
      .finally(() => setLoading(false));
  };
  return (
    <details className="text-[13px]" onToggle={(e) => e.currentTarget.open && events === null && !loading && load()}>
      <summary className="cursor-pointer text-muted">Activity</summary>
      {failed ? <p className="mt-1 text-muted">Couldn&apos;t load the activity — close this and open it again.</p> : null}
      {events && !events.length ? <p className="mt-1 text-muted">No calls yet.</p> : null}
      {events?.length ? (
        <ul aria-label="Token activity" className="mt-1 flex flex-col gap-0.5">
          {events.map((ev, i) => (
            <li key={i} className="text-muted">
              <span className="font-mono text-text">{ev.call}</span>
              {ev.agent ? ` · ${ev.agent}` : ""} · {ev.outcome}
              {ev.detail ? ` · ${ev.detail}` : ""}
              {ev.at ? ` · ${whenWords(ev.at)}` : ""}
            </li>
          ))}
        </ul>
      ) : null}
      {next ? (
        <Button variant="tertiary" size="sm" disabled={loading} onClick={() => load(next)}>
          Show more
        </Button>
      ) : null}
    </details>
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
  const curl = curlExample(baseUrl);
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
      <h3 className="mt-2 text-[13px] font-semibold text-text">Or try it with curl</h3>
      <pre aria-label="curl example" className="overflow-x-auto rounded-input bg-surface p-3 font-mono text-[12px] leading-relaxed">
        {curl}
      </pre>
      <div>
        <Button variant="tertiary" size="sm" aria-label="Copy the curl line" onClick={() => void copyText(curl, "Command")}>
          <Copy aria-hidden="true" /> Copy
        </Button>
      </div>
    </div>
  );
}

export interface CreateFormProps {
  agents: ProjectSummary[];
  busy: boolean;
  onCreate: (body: Parameters<typeof createPersonalToken>[0]) => void;
  /** the owner's own daily cap in dollars, when known: the form starts at the lower of it and $10 */
  ownerCap?: number | null;
}

/** Name, permissions, reach, daily cap, risky-action confirmation and when it expires. */
export function CreateTokenForm({ agents, busy, onCreate, ownerCap = null }: CreateFormProps) {
  const [name, setName] = useState("");
  const [permissions, setPermissions] = useState<Permission[]>([]);
  const [all, setAll] = useState(true);
  const [chosen, setChosen] = useState<string[]>([]);
  // Until the person types one, the cap follows the owner's (which may load after the form opens).
  const [typedCap, setCap] = useState<string | null>(null);
  const cap = typedCap ?? defaultCap(ownerCap);
  const [expiry, setExpiry] = useState<"30" | "90" | "date">("90");
  const [date, setDate] = useState("");
  const [confirmRisky, setConfirmRisky] = useState(true);
  const ready = canCreate({ name, permissions, all, chosen, cap, expiry, date, ownerCap });
  const reach = needsReach(permissions);
  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!ready || busy) return;
        onCreate(tokenBody({ name, permissions, all, chosen, cap, expiry, date, confirmRisky }));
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
        <legend className="text-[13px] font-semibold text-text">Can</legend>
        {OFFERED_PERMISSIONS.map((p) => (
          <label key={p.value} className="flex items-start gap-2 text-[15px]">
            <input
              type="checkbox"
              className="mt-1"
              checked={permissions.includes(p.value)}
              onChange={(ev) => setPermissions((c) => (ev.target.checked ? [...c, p.value] : c.filter((x) => x !== p.value)))}
            />
            <span>{p.description}</span>
          </label>
        ))}
        {approveWithoutUse(permissions) ? <p className="text-[13px] text-danger">{APPROVE_NEEDS_USE}</p> : null}
      </fieldset>
      <fieldset className="flex flex-col gap-1.5">
        <legend className="text-[13px] font-semibold text-text">Reaches</legend>
        <label className="flex items-center gap-2 text-[15px]">
          <input type="radio" name="reach" checked={all} onChange={() => setAll(true)} /> All agents
        </label>
        {all ? <p className="ml-6 text-[13px] text-muted">{ALL_AGENTS_REACH}</p> : null}
        <label className="flex items-center gap-2 text-[15px]">
          <input type="radio" name="reach" checked={!all} onChange={() => setAll(false)} /> Choose agents
        </label>
        {!all ? (
          agents.length ? (
            <ul aria-label="Agents" className="ml-6 flex flex-col gap-1">
              {agents.map((a) => (
                <li key={a.id}>
                  <label className="flex items-center gap-2 text-[15px]">
                    <input
                      type="checkbox"
                      checked={chosen.includes(a.id)}
                      onChange={(ev) => setChosen((c) => (ev.target.checked ? [...c, a.id] : c.filter((x) => x !== a.id)))}
                    />
                    {a.title}
                  </label>
                </li>
              ))}
            </ul>
          ) : (
            <p className="ml-6 text-[13px] text-muted">You have no agents yet.</p>
          )
        ) : null}
        {permissions.length && !reach ? <p className="text-[13px] text-muted">Delegate on its own doesn&apos;t need a reach.</p> : null}
      </fieldset>
      <div className="flex flex-col gap-1">
        <label htmlFor="token-cap" className="text-[13px] font-semibold text-text">
          Daily spending cap (dollars)
        </label>
        <Input id="token-cap" aria-describedby="token-cap-d" type="number" min="0.50" max={ownerCap ?? undefined} step="0.01" inputMode="decimal" value={cap} onChange={(e) => setCap(e.target.value)} className="max-w-32" />
        <p id="token-cap-d" className="text-[13px] text-muted">
          At most your own daily cap{ownerCap != null ? ` of $${ownerCap.toFixed(2)}` : ""}, and at least $0.50
        </p>
      </div>
      <div className="flex flex-col gap-1">
        <label className="flex items-center gap-2 text-[15px]">
          <input type="checkbox" checked={confirmRisky} onChange={(e) => setConfirmRisky(e.target.checked)} aria-describedby="token-risky-d" /> Confirm risky actions in Zerolag
        </label>
        <p id="token-risky-d" className={confirmRisky ? "ml-6 text-[13px] text-muted" : "ml-6 text-[13px] text-danger"}>
          {confirmRisky ? "Deploying and other risky actions will wait for you here." : RISKY_OFF_WARNING}
        </p>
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

/** Loads the owner's tokens and agents; handles create and revoke. */
export function PersonalAccess() {
  const [tokens, setTokens] = useState<PersonalToken[] | null>(null);
  const [baseUrl, setBaseUrl] = useState("");
  const [agents, setAgents] = useState<ProjectSummary[]>([]);
  const [ownerCap, setOwnerCap] = useState<number | null>(null);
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
    listProjects().then(
      (l) => live && setAgents(l),
      () => {},
    );
    // So the cap starts where the server allows; without it the server's sentence shows.
    getUsageToday().then(
      (t) => {
        const cap = Number(t.cap_usd);
        if (live && Number.isFinite(cap)) setOwnerCap(cap);
      },
      () => {},
    );
    return () => {
      live = false;
    };
  }, []);

  const names = Object.fromEntries(agents.map((a) => [a.id, a.title]));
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
          agents={agents}
          ownerCap={ownerCap}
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
