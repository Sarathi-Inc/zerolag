"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Copy, KeyRound, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  OUTSIDE_OFF_NOTE,
  REVOKE_NOTE,
  ROTATE_CONFIRM,
  SHOWN_ONCE,
  TURN_OFF_CONFIRM,
  createOutsideKey,
  disableOutsideAccess,
  enableOutsideAccess,
  a2aCardUrl,
  fromOutside,
  getOutsideAccess,
  mcpSnippet,
  outsideHref,
  outsideSnippet,
  outsideStatus,
  revokeOutsideKey,
  rotateWebhookSecret,
  whenWords,
  type OutsideAccess,
} from "@/lib/employees";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";

const linkClass =
  "font-medium text-primary-ink underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none";

async function copyText(text: string, what: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast(`${what} copied`);
  } catch {
    toast(`Couldn't copy the ${what.toLowerCase()} — select it and copy it yourself.`);
  }
}

/** A secret shown once: in a box to copy from, with the warning, until the person is done. */
export function OnceBox({ label, value, onDone }: { label: string; value: string; onDone: () => void }) {
  return (
    <div role="group" aria-label={label} className="flex flex-col gap-2 rounded-input border border-border bg-surface-muted p-3">
      <p className="text-[13px] font-medium text-text">{label}</p>
      <code className="block break-all rounded-input bg-surface px-2 py-1.5 font-mono text-[13px] text-text">{value}</code>
      <p className="text-[13px] text-muted">{SHOWN_ONCE}</p>
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" size="sm" onClick={() => void copyText(value, label)}>
          <Copy aria-hidden="true" /> Copy
        </Button>
        <Button variant="tertiary" size="sm" onClick={onDone}>
          Done
        </Button>
      </div>
    </div>
  );
}

export interface OutsideViewProps {
  projectId: string;
  data: OutsideAccess;
  busy: boolean;
  /** a key just made: its text is shown once */
  newKey: { name: string; plaintext: string } | null;
  /** a webhook secret just made: shown once */
  secret: string | null;
  keyName: string;
  onKeyName: (v: string) => void;
  onTurnOn: () => void;
  onAskTurnOff: () => void;
  onCreateKey: () => void;
  onRevoke: (id: string) => void;
  onRotate: () => void;
  onCloseKey: () => void;
  onCloseSecret: () => void;
}

/** What the Outside access block shows, from what the API said. */
export function OutsideAccessView(p: OutsideViewProps) {
  const { data } = p;
  if (!data.enabled) {
    return (
      <div className="flex flex-col gap-3">
        <p className="text-muted">{OUTSIDE_OFF_NOTE}</p>
        <div>
          <Button variant="secondary" onClick={p.onTurnOn} disabled={p.busy}>
            Turn on
          </Button>
        </div>
      </div>
    );
  }
  const base = data.base_url ?? "";
  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-col gap-1.5">
        <h3 className="text-[13px] font-semibold text-text">Address</h3>
        <div className="flex flex-wrap items-center gap-2">
          <code className="min-w-0 break-all rounded-input bg-surface-muted px-2 py-1 font-mono text-[13px]">{base}</code>
          <Button variant="tertiary" size="sm" aria-label="Copy the address" onClick={() => void copyText(base, "Address")}>
            <Copy aria-hidden="true" /> Copy
          </Button>
        </div>
      </div>

      <div className="flex flex-col gap-2">
        <h3 className="text-[13px] font-semibold text-text">Keys</h3>
        {data.keys.length ? (
          <ul aria-label="Keys" className="flex flex-col gap-2">
            {data.keys.map((k) => (
              <li key={k.id} className="flex flex-wrap items-center justify-between gap-2 rounded-input border border-border px-3 py-2">
                <div className="min-w-0">
                  <p className="truncate font-medium">{k.name}</p>
                  <p className="text-[13px] text-muted">
                    Made {whenWords(k.created_at) || "recently"} ·{" "}
                    {k.last_used_at ? `Last used ${whenWords(k.last_used_at)}` : "Never used"}
                  </p>
                </div>
                <Button variant="tertiary" size="sm" aria-label={`Revoke ${k.name}`} disabled={p.busy} onClick={() => p.onRevoke(k.id)}>
                  Revoke
                </Button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-muted">No keys yet. Make one for each piece of software.</p>
        )}
        {data.keys.length ? <p className="text-[13px] text-muted">{REVOKE_NOTE}</p> : null}
        {p.newKey ? (
          <OnceBox label={`Key “${p.newKey.name}”`} value={p.newKey.plaintext} onDone={p.onCloseKey} />
        ) : (
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              p.onCreateKey();
            }}
          >
            <Input
              aria-label="Key name"
              placeholder="Name it, such as billing backend"
              maxLength={60}
              value={p.keyName}
              onChange={(e) => p.onKeyName(e.target.value)}
              className="max-w-64"
            />
            <Button type="submit" variant="secondary" disabled={p.busy || !p.keyName.trim()}>
              <KeyRound aria-hidden="true" /> Create key
            </Button>
          </form>
        )}
      </div>

      <div className="flex flex-col gap-2">
        <h3 className="text-[13px] font-semibold text-text">Webhook secret</h3>
        <p className="text-[13px] text-muted">
          Signs the messages Zerolag sends to your webhook, so you can check they are ours.{" "}
          {data.has_webhook_secret ? "One is set." : "None yet."}
        </p>
        {p.secret ? <OnceBox label="Webhook secret" value={p.secret} onDone={p.onCloseSecret} /> : null}
        <div>
          <Button variant="tertiary" size="sm" onClick={p.onRotate} disabled={p.busy}>
            <RefreshCw aria-hidden="true" /> Rotate
          </Button>
        </div>
      </div>

      <div className="flex flex-col gap-1.5">
        <h3 className="text-[13px] font-semibold text-text">Hand it a task</h3>
        <pre aria-label="Example call" className="overflow-x-auto rounded-input bg-surface-muted p-3 font-mono text-[12px] leading-relaxed">
          {outsideSnippet(base)}
        </pre>
        <p className="text-[13px] text-muted">Put one of your keys in place of $KEY.</p>
      </div>

      <div className="flex flex-col gap-1.5">
        <h3 className="text-[13px] font-semibold text-text">Use it from an MCP client</h3>
        <pre aria-label="MCP client config" className="overflow-x-auto rounded-input bg-surface-muted p-3 font-mono text-[12px] leading-relaxed">
          {mcpSnippet(base)}
        </pre>
        <div>
          <Button variant="tertiary" size="sm" aria-label="Copy the MCP config" onClick={() => void copyText(mcpSnippet(base), "MCP config")}>
            <Copy aria-hidden="true" /> Copy
          </Button>
        </div>
        <p className="text-[13px] text-muted">Put one of your keys in place of &lt;your key&gt;.</p>
      </div>

      <div className="flex flex-col gap-1.5">
        <h3 className="text-[13px] font-semibold text-text">Use it over A2A</h3>
        <div className="flex flex-wrap items-center gap-2">
          <code aria-label="A2A card address" className="min-w-0 break-all rounded-input bg-surface-muted px-2 py-1 font-mono text-[13px]">
            {a2aCardUrl(base)}
          </code>
          <Button variant="tertiary" size="sm" aria-label="Copy the card address" onClick={() => void copyText(a2aCardUrl(base), "Card address")}>
            <Copy aria-hidden="true" /> Copy
          </Button>
        </div>
        <p className="text-[13px] text-muted">The card is public. Calls need one of your keys.</p>
      </div>

      <div className="flex flex-col gap-2">
        <h3 className="text-[13px] font-semibold text-text">Recent tasks from outside</h3>
        {data.recent_tasks.length ? (
          <ul aria-label="Recent tasks from outside" className="flex flex-col gap-1.5">
            {data.recent_tasks.map((t) => (
              <li key={t.id} className="flex flex-wrap items-baseline justify-between gap-2">
                <span className="min-w-0 truncate">
                  {t.thread_id ? (
                    <Link href={outsideHref(p.projectId, t.thread_id)} className={linkClass}>
                      {t.title || "Task"}
                    </Link>
                  ) : (
                    (t.title || "Task")
                  )}
                </span>
                <span className="text-[13px] text-muted">
                  {fromOutside(t.key_name)} · {outsideStatus(t.status)}
                  {t.created_at ? ` · ${whenWords(t.created_at)}` : ""}
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-muted">None yet.</p>
        )}
      </div>

      <div>
        <Button variant="tertiary" onClick={p.onAskTurnOff} disabled={p.busy}>
          Turn off
        </Button>
      </div>
    </div>
  );
}

/** Loads the employee's outside access and handles its buttons. `projectId` is the agent page id. */
export function OutsideAccessSection({ projectId }: { projectId: string }) {
  const [data, setData] = useState<OutsideAccess | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [newKey, setNewKey] = useState<{ name: string; plaintext: string } | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const [keyName, setKeyName] = useState("");
  const [asking, setAsking] = useState(false);
  const [rotating, setRotating] = useState(false);

  useEffect(() => {
    let live = true;
    getOutsideAccess(projectId).then(
      (d) => live && setData(d),
      (e) => live && setFailed(errorMessage(e, "Couldn't load outside access — try again.")),
    );
    return () => {
      live = false;
    };
  }, [projectId]);

  async function run(fn: () => Promise<void>) {
    setBusy(true);
    try {
      await fn();
    } catch (e) {
      toast(errorMessage(e, "Couldn't do that — try again."));
    } finally {
      setBusy(false);
    }
  }
  const reload = async () => setData(await getOutsideAccess(projectId));

  if (failed) return <p className="text-muted">{failed}</p>;
  if (!data) return <Skeleton className="h-16 w-full" />;
  return (
    <>
      <OutsideAccessView
        projectId={projectId}
        data={data}
        busy={busy}
        newKey={newKey}
        secret={secret}
        keyName={keyName}
        onKeyName={setKeyName}
        onTurnOn={() =>
          void run(async () => {
            const d = await enableOutsideAccess(projectId);
            const { webhook_secret, ...rest } = d;
            setSecret(webhook_secret ?? null);
            setData(rest);
          })
        }
        onAskTurnOff={() => setAsking(true)}
        onCreateKey={() =>
          void run(async () => {
            const r = await createOutsideKey(projectId, keyName.trim());
            setNewKey({ name: r.key.name, plaintext: r.plaintext });
            setKeyName("");
            await reload().catch(() => {});
          })
        }
        onRevoke={(id) =>
          void run(async () => {
            await revokeOutsideKey(projectId, id);
            await reload();
          })
        }
        onRotate={() => setRotating(true)}
        onCloseKey={() => setNewKey(null)}
        onCloseSecret={() => setSecret(null)}
      />
      <ConfirmDialog
        open={rotating}
        onOpenChange={setRotating}
        title="Rotate the webhook secret"
        description={ROTATE_CONFIRM}
        confirmLabel="Rotate"
        onConfirm={async () => {
          try {
            setSecret(await rotateWebhookSecret(projectId));
            await reload().catch(() => {});
          } catch (e) {
            toast(errorMessage(e, "Couldn't rotate it — try again."));
          }
          setRotating(false);
        }}
      />
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title="Turn off outside access"
        description={TURN_OFF_CONFIRM}
        confirmLabel="Turn off"
        destructive
        onConfirm={async () => {
          try {
            await disableOutsideAccess(projectId);
            setNewKey(null);
            setSecret(null);
            await reload();
          } catch (e) {
            toast(errorMessage(e, "Couldn't turn it off — try again."));
          }
          setAsking(false);
        }}
      />
    </>
  );
}
