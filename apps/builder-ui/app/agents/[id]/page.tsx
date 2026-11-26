"use client";

// One agent (#170): what it does, what it may do, and running it. A run goes through the
// usual admission (POST /v1/agents/{id}/runs), then its page follows it.

import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { ApiError } from "@/lib/api";
import { specConnectors, unbound, type Connection } from "@/lib/connections";
import {
  fileProperties,
  sizeText,
  uploadAndScan,
  withFiles,
  type FileProperty,
  type FileView,
} from "@/lib/files";
import { sampleInput } from "@/lib/sample";
import { canCancelRuns, canUnpublish, unpublishedText, type Unpublished } from "@/lib/unpublish";
import {
  canTurnOn,
  checkedText,
  describeTrigger,
  firingText,
  stateText,
  triggerRows,
  type DeclaredTrigger,
  type TriggerView,
} from "@/lib/triggers";
import { Header } from "../../header";
import { Session, useSession } from "../../session";

export default function Agent() {
  return (
    <Session>
      <Header />
      <main className="page">
        <AgentDetails />
      </main>
    </Session>
  );
}

interface AgentView {
  agent_id: string;
  version: string;
  published_at: string | null;
  spec: {
    metadata?: { name?: string; description?: string };
    contract?: { input?: { properties?: Record<string, unknown> } };
    permissions?: { connector_actions?: string[]; side_effects?: boolean };
    approvals?: { connector_action: string; approver_roles: string[] }[];
    workflow?: { nodes?: { id: string; type: string; approver_roles?: string[] }[] };
    connectors?: Record<string, { connector_id?: string }>;
    triggers?: Record<string, DeclaredTrigger>;
    chat?: { reply: string };
  };
}

function AgentDetails() {
  const { id } = useParams<{ id: string }>();
  const { api } = useSession();
  const [agent, setAgent] = useState<AgentView | null>(null);
  const [input, setInput] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [bindings, setBindings] = useState<Record<string, string>>({});

  useEffect(() => {
    api
      .get<AgentView>(`/v1/agents/${encodeURIComponent(id)}`)
      .then((a) => {
        setAgent(a);
        setInput(JSON.stringify(sampleInput(a.spec.contract?.input as never), null, 2));
      })
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, [api, id]);

  async function run() {
    setProblem(null);
    let parsed: unknown;
    try {
      parsed = JSON.parse(input);
    } catch {
      setProblem("The input isn't valid JSON.");
      return;
    }
    setStarting(true);
    try {
      const started = await api.post<{ id: string }>(`/v1/agents/${encodeURIComponent(id)}/runs`, {
        input: parsed,
      });
      window.location.assign(`/runs/${encodeURIComponent(started.id)}`);
    } catch (err) {
      setProblem(
        err instanceof ApiError ? `${err.message}` : err instanceof Error ? err.message : String(err),
      );
      setStarting(false);
    }
  }

  if (problem && !agent) return <p role="alert">{problem}</p>;
  if (!agent) return <p aria-busy="true">Loading the agent…</p>;
  const actions = agent.spec.permissions?.connector_actions ?? [];
  const approvals = (agent.spec.workflow?.nodes ?? []).filter((n) => n.type === "approval");
  return (
    <section>
      <p className="muted small">
        <a href="/">Agents</a> / {agent.agent_id}
      </p>
      <h1>
        {agent.spec.metadata?.name ?? agent.agent_id}{" "}
        <span className="muted small">
          {agent.agent_id}@{agent.version}
        </span>
      </h1>
      {agent.spec.metadata?.description && <p>{agent.spec.metadata.description}</p>}
      {agent.spec.chat && (
        <p>
          <a className="button primary" href={`/agents/${encodeURIComponent(agent.agent_id)}/chat`}>
            Chat with it
          </a>
        </p>
      )}
      <h2>What it may do</h2>
      <ul>
        {actions.length === 0 && <li>It uses no connectors.</li>}
        {actions.map((a) => (
          <li key={a}>
            <code>{a}</code>
          </li>
        ))}
        {agent.spec.permissions?.side_effects && <li>It may change things outside itself.</li>}
        {approvals.map((n) => (
          <li key={n.id}>
            A person with the {(n.approver_roles ?? []).join(" or ")} role approves at <code>{n.id}</code>.
          </li>
        ))}
      </ul>
      <Bindings agentId={agent.agent_id} spec={agent.spec} onChange={setBindings} />
      <Triggers agentId={agent.agent_id} declared={agent.spec.triggers} />
      <h2>Run it</h2>
      {unbound(specConnectors(agent.spec), bindings).length > 0 && (
        <p role="note" className="muted">
          Not every connector has a connection yet, so a run would be refused.
        </p>
      )}
      {fileProperties(agent.spec.contract?.input as never).map((prop) => (
        <FilePicker
          key={prop.name}
          prop={prop}
          onChange={(files) => {
            try {
              const current = JSON.parse(input || "{}") as Record<string, unknown>;
              setInput(JSON.stringify(withFiles(current, prop, files), null, 2));
            } catch {
              setProblem("The input isn't valid JSON, so the file couldn't be added to it.");
            }
          }}
        />
      ))}
      <label className="small muted" htmlFor="input">
        Its input, as JSON
      </label>
      <textarea
        id="input"
        className="json"
        rows={8}
        value={input}
        onChange={(e) => setInput(e.target.value)}
      />
      {problem && <p role="alert">{problem}</p>}
      <button className="primary" onClick={run} disabled={starting}>
        {starting ? "Starting…" : "Run"}
      </button>
      <Unpublish agentId={agent.agent_id} />
    </section>
  );
}

// Take the agent offline (#276): asked twice, inline (never a browser dialog). New runs,
// MCP calls and A2A messages are refused; its triggers pause; runs going finish unless
// you cancel them. Publishing the same spec again brings it back.
function Unpublish({ agentId }: { agentId: string }) {
  const { api, me } = useSession();
  const [asking, setAsking] = useState(false);
  const [cancelRuns, setCancelRuns] = useState(false);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<Unpublished | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  if (!canUnpublish(me.roles)) return null;

  async function unpublish() {
    setBusy(true);
    setProblem(null);
    try {
      const query = cancelRuns ? "?cancel_runs=true" : "";
      setDone(await api.del<Unpublished>(`/v1/agents/${encodeURIComponent(agentId)}${query}`));
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  if (done)
    return (
      <>
        <h2>Unpublished</h2>
        <p role="status">{unpublishedText(done)}</p>
        <p>
          <a href="/">Back to agents</a>
        </p>
      </>
    );
  return (
    <>
      <h2>Take it offline</h2>
      {!asking ? (
        <button onClick={() => setAsking(true)}>Unpublish…</button>
      ) : (
        <div role="group" aria-label="Unpublish this agent">
          <p>
            Nothing new starts on <code>{agentId}</code>, from here, MCP or A2A, and its triggers
            pause. Its runs and files stay until retention. Publishing the same spec again brings
            it back.
          </p>
          {canCancelRuns(me.roles) && (
            <label>
              <input type="checkbox" checked={cancelRuns} onChange={(e) => setCancelRuns(e.target.checked)} />{" "}
              Also cancel its runs that are still going
            </label>
          )}
          <p>
            <button className="danger" onClick={unpublish} disabled={busy}>
              {busy ? "Unpublishing…" : "Yes, unpublish it"}
            </button>{" "}
            <button onClick={() => setAsking(false)} disabled={busy}>
              Keep it
            </button>
          </p>
        </div>
      )}
      {problem && <p role="alert">{problem}</p>}
    </>
  );
}

// A file the run takes (ADR 0019, #244): picked, uploaded, scanned, then set in the input
// by its reference. Only a clean file is set; a refused one says why.
function FilePicker({ prop, onChange }: { prop: FileProperty; onChange: (f: FileView[]) => void }) {
  const { api } = useSession();
  const [files, setFiles] = useState<FileView[]>([]);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function picked(list: FileList | null) {
    if (!list?.length) return;
    setProblem(null);
    setBusy(true);
    try {
      const done: FileView[] = [];
      for (const file of Array.from(list)) {
        const view = await uploadAndScan(api, file);
        if (view.state !== "clean") {
          setProblem(
            view.state === "refused"
              ? `${file.name} was refused: ${view.reason ?? "it isn't safe to use"}`
              : `${file.name} is still being scanned; try again in a moment.`,
          );
          continue;
        }
        done.push(view);
      }
      const next = prop.many ? [...files, ...done] : done.slice(-1);
      setFiles(next);
      onChange(next);
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const id = `file-${prop.name}`;
  return (
    <div className="file-picker">
      <label className="small muted" htmlFor={id}>
        {prop.name} {prop.many ? "(files)" : "(a file)"}
      </label>
      <input
        id={id}
        type="file"
        accept={prop.accept}
        multiple={prop.many}
        disabled={busy}
        onChange={(e) => {
          void picked(e.target.files);
          e.target.value = "";
        }}
      />
      {busy && <p aria-busy="true" className="small muted">Uploading and scanning…</p>}
      {files.length > 0 && (
        <ul className="small">
          {files.map((f) => (
            <li key={f.file_id}>
              {f.name} <span className="muted">({sizeText(f.size)})</span>
            </li>
          ))}
        </ul>
      )}
      {problem && <p role="alert">{problem}</p>}
    </div>
  );
}

// Which connection each of the agent's connectors uses (#216). Owners and admins choose,
// from shared connections and their own; everyone sees what's chosen.
function Bindings({
  agentId,
  spec,
  onChange,
}: {
  agentId: string;
  spec: AgentView["spec"];
  onChange: (b: Record<string, string>) => void;
}) {
  const { api, me } = useSession();
  const needed = specConnectors(spec);
  const names = Object.keys(needed).sort();
  const [bound, setBound] = useState<Record<string, string>>({});
  const [connections, setConnections] = useState<Connection[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const canBind = me.roles.includes("owner") || me.roles.includes("admin");
  const path = `/v1/agents/${encodeURIComponent(agentId)}/bindings`;

  useEffect(() => {
    if (names.length === 0) return;
    Promise.all([
      api.get<{ bindings: Record<string, string> }>(path),
      api.get<{ connections: Connection[] }>("/v1/connections"),
    ])
      .then(([b, c]) => {
        setBound(b.bindings);
        onChange(b.bindings);
        setConnections(c.connections);
      })
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, path, names.length]);

  if (names.length === 0) return null;

  async function save() {
    setProblem(null);
    setSaved(false);
    try {
      const chosen = Object.fromEntries(Object.entries(bound).filter(([, id]) => id));
      const done = await api.put<{ bindings: Record<string, string> }>(path, {
        bindings: chosen,
      });
      setBound(done.bindings);
      onChange(done.bindings);
      setSaved(true);
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    }
  }

  const label = (id: string) => connections.find((c) => c.id === id)?.display_name ?? id;
  return (
    <>
      <h2>Connections it uses</h2>
      <ul>
        {names.map((name) => {
          const choices = connections.filter(
            (c) =>
              c.connector_id === needed[name] &&
              c.status === "active" &&
              (c.shared || c.owner_principal_id === me.principal_id),
          );
          return (
            <li key={name}>
              <code>{name}</code> ({needed[name]}):{" "}
              {canBind ? (
                <select
                  value={bound[name] ?? ""}
                  onChange={(e) => setBound({ ...bound, [name]: e.target.value })}
                >
                  <option value="">None</option>
                  {choices.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.display_name}
                      {c.shared ? "" : " (yours)"}
                    </option>
                  ))}
                </select>
              ) : bound[name] ? (
                label(bound[name])
              ) : (
                <span className="badge bad">none yet</span>
              )}
              {canBind && choices.length === 0 && (
                <span className="muted small">
                  {" "}
                  No {needed[name]} connection yet: <a href="/connections">connect one</a>.
                </span>
              )}
            </li>
          );
        })}
      </ul>
      {canBind && (
        <p>
          <button onClick={save}>Save connections</button>
          {saved && <span className="muted small"> Saved.</span>}
        </p>
      )}
      {problem && <p role="alert">{problem}</p>}
    </>
  );
}

// How it starts itself (ADR 0018, #241). A trigger is declared by the spec; someone who
// manages triggers turns it on, and its runs run as them.
function Triggers({
  agentId,
  declared,
}: {
  agentId: string;
  declared: Record<string, DeclaredTrigger> | undefined;
}) {
  const { api, me } = useSession();
  const [on, setOn] = useState<TriggerView[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const names = Object.keys(declared ?? {});
  const base = `/v1/agents/${encodeURIComponent(agentId)}/triggers`;

  async function load() {
    const found = await api.get<{ triggers: TriggerView[] }>(
      `/v1/triggers?agent_id=${encodeURIComponent(agentId)}`,
    );
    setOn(found.triggers);
  }

  useEffect(() => {
    if (names.length === 0) return;
    load().catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, agentId, names.length]);

  if (names.length === 0) return null;

  async function act(name: string, action: "enable" | "pause" | "resume" | "fire" | "delete") {
    setProblem(null);
    setBusy(`${name}:${action}`);
    try {
      const path = `${base}/${encodeURIComponent(name)}`;
      if (action === "delete") await api.del(path);
      else await api.post(`${path}/${action}`);
      await load();
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  }

  const manages = canTurnOn(me.roles);
  return (
    <>
      <h2>How it starts itself</h2>
      <ul>
        {triggerRows(declared, on).map(({ name, declared: d, view }) => (
          <li key={name}>
            <code>{name}</code>: {describeTrigger(d)}.{" "}
            {view ? (
              <>
                <span className={view.state === "on" ? "badge ok" : "badge bad"}>{stateText(view)}</span>
                {checkedText(view) && <span className="muted small"> {checkedText(view)}</span>}
                {view.state === "on" && view.next_firings[0] && (
                  <span className="muted small"> Next: {new Date(view.next_firings[0]).toLocaleString()}.</span>
                )}
                {view.firings[0] && (
                  <span className="muted small">
                    {" "}
                    Last: {firingText(view.firings[0])}
                    {view.firings[0].run_id && (
                      <>
                        {" "}
                        (<a href={`/runs/${encodeURIComponent(view.firings[0].run_id)}`}>its run</a>)
                      </>
                    )}
                    .
                  </span>
                )}{" "}
                {view.state === "on" ? (
                  <>
                    <button onClick={() => act(name, "fire")} disabled={busy !== null}>
                      Fire now
                    </button>{" "}
                    <button onClick={() => act(name, "pause")} disabled={busy !== null}>
                      Pause
                    </button>
                  </>
                ) : (
                  <button onClick={() => act(name, "resume")} disabled={busy !== null}>
                    Resume
                  </button>
                )}{" "}
                <button onClick={() => act(name, "delete")} disabled={busy !== null}>
                  Turn off
                </button>
              </>
            ) : manages ? (
              <button className="primary" onClick={() => act(name, "enable")} disabled={busy !== null}>
                Turn on, as you
              </button>
            ) : (
              <span className="muted small">Off. An owner, admin or operator can turn it on.</span>
            )}
          </li>
        ))}
      </ul>
      {problem && <p role="alert">{problem}</p>}
    </>
  );
}
