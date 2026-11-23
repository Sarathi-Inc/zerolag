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
import { Header } from "../header";
import { Session, useSession } from "../session";

export default function Connections() {
  return (
    <Session>
      <Header />
      <main className="page">
        <ConnectionList />
      </main>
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
    try {
      await api.del(`/v1/connections/${encodeURIComponent(c.id)}`);
      await load();
    } catch (err) {
      setProblem(message(err));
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
    <section>
      <h1>Connections</h1>
      <p className="muted">
        The accounts and keys your agents use. Tokens and keys are kept in the platform&apos;s
        secret store and never shown again.
      </p>
      {problem && <p role="alert">{problem}</p>}
      {connections === null ? (
        <p aria-busy="true">Loading…</p>
      ) : connections.length === 0 ? (
        <p>No connections yet.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Service</th>
              <th>For</th>
              <th>Status</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {connections.map((c) => (
              <tr key={c.id}>
                <td>
                  {c.display_name}
                  <div className="muted small">
                    <code>{c.id}</code>
                  </div>
                </td>
                <td>{title(c.connector_id)}</td>
                <td>{whoFor(c, me.principal_id)}</td>
                <td>
                  <span className={`badge ${c.status === "active" ? "ok" : "bad"}`}>
                    {statusText(c)}
                  </span>
                </td>
                <td>
                  {c.can_manage && c.status === "needs_reauth" && (
                    <button onClick={() => signInAgain(c)}>Sign in again</button>
                  )}{" "}
                  {c.can_manage && <button onClick={() => revoke(c)}>Revoke</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <Connect connectors={connectors} admin={admin} onDone={load} onProblem={setProblem} />
    </section>
  );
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
    <form onSubmit={connect}>
      <h2>Connect</h2>
      <label>
        Service{" "}
        <select value={connector} onChange={(e) => setConnector(e.target.value)} required>
          <option value="">Choose…</option>
          {connectors.map((c) => (
            <option key={c.id} value={c.id}>
              {c.title}
            </option>
          ))}
        </select>
      </label>{" "}
      <label>
        Name{" "}
        <input
          value={name}
          placeholder={chosen?.title ?? "e.g. Support inbox"}
          onChange={(e) => setName(e.target.value)}
        />
      </label>
      {chosen && chosen.auth !== "oauth2" && (
        <label>
          {" "}
          API key{" "}
          <input
            type="password"
            autoComplete="off"
            value={key}
            onChange={(e) => setKey(e.target.value)}
            required
          />
        </label>
      )}
      {admin && (
        <label>
          {" "}
          <input type="checkbox" checked={shared} onChange={(e) => setShared(e.target.checked)} />{" "}
          Shared with everyone in the tenant
        </label>
      )}
      {chosen && chosen.scopes.length > 0 && (
        <p className="muted small">
          It asks for: {chosen.scopes.map((s) => <code key={s}>{s} </code>)}
        </p>
      )}
      <p>
        <button className="primary" type="submit" disabled={!chosen || busy}>
          {chosen?.auth === "oauth2" ? `Sign in to ${chosen.title}` : "Connect"}
        </button>
      </p>
    </form>
  );
}
