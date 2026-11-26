"use client";

// Connections (#216): the accounts and keys agents use. Connect your own; owners and
// admins also connect shared ones, for the whole tenant. Signing in happens at the
// provider, which sends you back to /connections/callback.

import { useCallback, useEffect, useState } from "react";
import { ApiError } from "@/lib/api";
import {
  statusText,
  whoFor,
  type Connected,
  type Connection,
  type Connector,
} from "@/lib/connections";
import { AgentMark } from "@/components/AgentMark";
import { AppShell } from "@/components/AppShell";
import { Button } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { EmptyState } from "@/components/EmptyState";
import { Field } from "@/components/Field";
import { List, Row } from "@/components/List";
import { PageHeader } from "@/components/PageHeader";
import { Panel } from "@/components/Panel";
import { Skeleton } from "@/components/Skeleton";
import { Status, type Tone } from "@/components/Status";
import { useToast } from "@/components/Toast";
import { Session, useSession } from "../session";

export default function Connections() {
  return (
    <Session>
      <AppShell>
        <ConnectionList />
      </AppShell>
    </Session>
  );
}

function message(err: unknown): string {
  return err instanceof ApiError || err instanceof Error ? err.message : String(err);
}

function ConnectionList() {
  const { api, me } = useSession();
  const [connectors, setConnectors] = useState<Connector[]>([]);
  const [connections, setConnections] = useState<Connection[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const admin = me.roles.includes("owner") || me.roles.includes("admin");
  const [revoking, setRevoking] = useState<Connection | null>(null);
  const [busy, setBusy] = useState(false);
  const toast = useToast();

  const load = useCallback(async () => {
    try {
      const [found, catalog] = await Promise.all([
        api.get<{ connections: Connection[] }>("/v1/connections"),
        api.get<{ connectors: Connector[] }>("/v1/connectors"),
      ]);
      setConnections(found.connections);
      setConnectors(catalog.connectors);
    } catch (err) {
      setProblem(message(err));
    }
  }, [api]);

  useEffect(() => {
    load();
  }, [load]);

  async function revoke(c: Connection) {
    setProblem(null);
    setBusy(true);
    try {
      await api.del(`/v1/connections/${encodeURIComponent(c.id)}`);
      toast("Revoked");
      await load();
    } catch (err) {
      setProblem(message(err));
    } finally {
      setBusy(false);
      setRevoking(null);
    }
  }

  async function signInAgain(c: Connection) {
    setProblem(null);
    try {
      const again = await api.post<Connected>(
        `/v1/connections/${encodeURIComponent(c.id)}/reauthorize`,
      );
      if (again.authorize_url) window.location.assign(again.authorize_url);
    } catch (err) {
      setProblem(message(err));
    }
  }

  const title = (id: string) => connectors.find((c) => c.id === id)?.title ?? id;
  return (
    <>
      <PageHeader
        title="Connections"
        description="The accounts and keys your agents use. Tokens and keys are kept in the platform's secret store and never shown again."
      />
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
      {connections === null ? (
        <Skeleton label="Loading connections" rows={3} />
      ) : connections.length === 0 ? (
        <EmptyState title="No connections yet. Connect an account below, then choose it on an agent's page." />
      ) : (
        <List label="Connections">
          {connections.map((c) => (
            <Row
              key={c.id}
              mark={<AgentMark id={c.connector_id} />}
              title={c.display_name}
              detail={
                <>
                  {title(c.connector_id)}, {whoFor(c, me.principal_id)}
                  <span className="mono-id item-sub">{c.id}</span>
                </>
              }
              trailing={
                <>
                  <Status tone={connectionTone(c.status)} title={c.status_reason ?? undefined}>
                    {statusText(c)}
                  </Status>
                  {c.can_manage && c.status === "needs_reauth" && (
                    <Button size="sm" variant="primary" onClick={() => signInAgain(c)}>
                      Sign in again
                    </Button>
                  )}
                  {c.can_manage && (
                    <Button size="sm" variant="quiet" onClick={() => setRevoking(c)}>
                      Revoke
                    </Button>
                  )}
                </>
              }
            />
          ))}
        </List>
      )}
      <ConfirmDialog
        open={revoking !== null}
        title={`Revoke ${revoking?.display_name ?? ""}?`}
        body={<p>Agents using it stop working until you connect again.</p>}
        confirmLabel="Revoke"
        busy={busy}
        onConfirm={() => revoking && revoke(revoking)}
        onCancel={() => setRevoking(null)}
      />
      <Connect connectors={connectors} admin={admin} onDone={load} onProblem={setProblem} />
    </>
  );
}

function connectionTone(status: Connection["status"]): Tone {
  return status === "active" ? "ok" : status === "pending" ? "wait" : "danger";
}

function Connect({
  connectors,
  admin,
  onDone,
  onProblem,
}: {
  connectors: Connector[];
  admin: boolean;
  onDone: () => Promise<void>;
  onProblem: (p: string | null) => void;
}) {
  const { api } = useSession();
  const [connector, setConnector] = useState("");
  const [name, setName] = useState("");
  const [shared, setShared] = useState(false);
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const chosen = connectors.find((c) => c.id === connector);

  async function connect(e: React.FormEvent) {
    e.preventDefault();
    if (!chosen) return;
    onProblem(null);
    setBusy(true);
    try {
      const made = await api.post<Connected>("/v1/connections", {
        connector: chosen.id,
        display_name: name || chosen.title,
        shared,
        ...(chosen.auth === "oauth2" ? {} : { credential: { api_key: key } }),
      });
      if (made.authorize_url) {
        window.location.assign(made.authorize_url); // to the provider, then back
        return;
      }
      setKey("");
      setName("");
      await onDone();
    } catch (err) {
      onProblem(message(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel title="Connect" labelledBy="connect" className="connect">
      <form onSubmit={connect}>
        <div className="form-grid">
          <Field label="Service">
            <select value={connector} onChange={(e) => setConnector(e.target.value)} required>
              <option value="">Choose…</option>
              {connectors.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.title}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Name">
            <input
              value={name}
              placeholder={chosen?.title ?? "e.g. Support inbox"}
              onChange={(e) => setName(e.target.value)}
            />
          </Field>
          {chosen && chosen.auth !== "oauth2" && (
            <Field label="API key" hint="Stored in the secret store; never shown again.">
              <input
                type="password"
                autoComplete="off"
                value={key}
                onChange={(e) => setKey(e.target.value)}
                required
              />
            </Field>
          )}
        </div>
        {admin && (
          <label className="check">
            <input type="checkbox" checked={shared} onChange={(e) => setShared(e.target.checked)} />
            Shared with everyone in the tenant
          </label>
        )}
        {chosen && chosen.scopes.length > 0 && (
          <p className="muted small scopes">
            It asks for:{" "}
            {chosen.scopes.map((s) => (
              <code key={s}>{s}</code>
            ))}
          </p>
        )}
        <Button variant="primary" type="submit" disabled={!chosen || busy}>
          {chosen?.auth === "oauth2" ? `Sign in to ${chosen.title}` : "Connect"}
        </Button>
      </form>
    </Panel>
  );
}
