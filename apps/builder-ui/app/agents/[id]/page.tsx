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
import {
  ChevronRight,
  MessageSquare,
  Play,
  Plug,
  ShieldCheck,
  TriangleAlert,
  Zap,
} from "lucide-react";
import { AgentMark } from "@/components/AgentMark";
import { AppShell } from "@/components/AppShell";
import { Button, ButtonLink } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Field } from "@/components/Field";
import { List, Row } from "@/components/List";
import { PageHeader } from "@/components/PageHeader";
import { Panel } from "@/components/Panel";
import { Skeleton } from "@/components/Skeleton";
import { Status } from "@/components/Status";
import { useToast } from "@/components/Toast";
import { exactTime, relativeTime } from "@/lib/time";
import { Session, useSession } from "../../session";

export default function Agent() {
  return (
    <Session>
      <AppShell>
        <AgentDetails />
      </AppShell>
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

  if (problem && !agent) return <p role="alert" className="alert">{problem}</p>;
  if (!agent) return <Skeleton label="Loading the agent" rows={3} />;
  const actions = agent.spec.permissions?.connector_actions ?? [];
  const approvals = (agent.spec.workflow?.nodes ?? []).filter((n) => n.type === "approval");
  const missing = unbound(specConnectors(agent.spec), bindings).length > 0;
  return (
    <>
      <nav className="crumbs" aria-label="Breadcrumb">
        <a href="/">Agents</a>
        <ChevronRight size={14} aria-hidden="true" />
        <span aria-current="page">{agent.agent_id}</span>
      </nav>
      <PageHeader
        mark={<AgentMark id={agent.agent_id} size={48} />}
        title={agent.spec.metadata?.name ?? agent.agent_id}
        description={
          <>
            <span className="mono-id">
              {agent.agent_id}@{agent.version}
            </span>
            {agent.published_at && (
              <span title={exactTime(agent.published_at)}>, published {relativeTime(agent.published_at)}</span>
            )}
          </>
        }
        actions={
          agent.spec.chat && (
            <ButtonLink variant="primary" href={`/agents/${encodeURIComponent(agent.agent_id)}/chat`}>
              <MessageSquare size={16} aria-hidden="true" />
              Chat with it
            </ButtonLink>
          )
        }
      />
      {agent.spec.metadata?.description && <p className="lede">{agent.spec.metadata.description}</p>}

      <Panel title="What it may do" labelledBy="may-do">
        <ul className="facts-list">
          {actions.length === 0 && (
            <li>
              <Plug size={16} aria-hidden="true" />
              It uses no connectors.
            </li>
          )}
          {actions.map((a) => (
            <li key={a}>
              <Plug size={16} aria-hidden="true" />
              <code>{a}</code>
            </li>
          ))}
          {agent.spec.permissions?.side_effects && (
            <li>
              <TriangleAlert size={16} aria-hidden="true" />
              It may change things outside itself.
            </li>
          )}
          {approvals.map((n) => (
            <li key={n.id}>
              <ShieldCheck size={16} aria-hidden="true" />
              <span>
                A person with the {(n.approver_roles ?? []).join(" or ")} role approves at <code>{n.id}</code>.
              </span>
            </li>
          ))}
        </ul>
      </Panel>
      <Bindings agentId={agent.agent_id} spec={agent.spec} onChange={setBindings} />
      <Triggers agentId={agent.agent_id} declared={agent.spec.triggers} />
      <Panel title="Run it" labelledBy="run-it">
        {missing && (
          <p role="note" className="note">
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
        <Field label="Its input, as JSON" error={problem ?? undefined}>
          <textarea id="input" className="json" rows={8} value={input} onChange={(e) => setInput(e.target.value)} />
        </Field>
        <Button variant="primary" onClick={run} disabled={starting}>
          <Play size={16} aria-hidden="true" />
          {starting ? "Starting…" : "Run"}
        </Button>
      </Panel>
      <Unpublish agentId={agent.agent_id} />
    </>
  );
}

// Take the agent offline (#276), behind a confirm dialog that names it. New runs, MCP calls
// and A2A messages are refused; its triggers pause; runs going finish unless you cancel them.
// Publishing the same spec again brings it back.
function Unpublish({ agentId }: { agentId: string }) {
  const { api, me } = useSession();
  const toast = useToast();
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
      toast("Unpublished");
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
      setAsking(false);
    }
  }

  if (done)
    return (
      <Panel title="Unpublished" labelledBy="unpublished">
        <p role="status">{unpublishedText(done)}</p>
        <ButtonLink href="/">Back to agents</ButtonLink>
      </Panel>
    );
  return (
    <Panel
      title="Take it offline"
      labelledBy="offline"
      description="Nothing new starts, and its triggers pause. Publishing the same spec again brings it back."
      actions={
        <Button variant="danger" onClick={() => setAsking(true)}>
          Unpublish…
        </Button>
      }
      className="sheet-quiet"
    >
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
      <ConfirmDialog
        open={asking}
        title={`Unpublish ${agentId}?`}
        body={
          <p>
            Nothing new starts on it, from here, MCP or A2A, and its triggers pause. Its runs and files
            stay until retention. Publishing the same spec again brings it back.
          </p>
        }
        confirmLabel="Unpublish"
        busy={busy}
        onConfirm={unpublish}
        onCancel={() => setAsking(false)}
      >
        {canCancelRuns(me.roles) && (
          <label>
            <input type="checkbox" checked={cancelRuns} onChange={(e) => setCancelRuns(e.target.checked)} />
            Also cancel its runs that are still going
          </label>
        )}
      </ConfirmDialog>
    </Panel>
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
    <div className="file-picker field">
      <label htmlFor={id}>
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
      {busy && <p aria-busy="true" className="field-hint">Uploading and scanning…</p>}
      {files.length > 0 && (
        <ul className="small file-list">
          {files.map((f) => (
            <li key={f.file_id}>
              {f.name} <span className="muted">({sizeText(f.size)})</span>
            </li>
          ))}
        </ul>
      )}
      {problem && <p role="alert" className="field-error">{problem}</p>}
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
    <Panel
      title="Connections it uses"
      labelledBy="uses"
      actions={
        canBind && (
          <Button onClick={save} size="sm">
            Save connections
          </Button>
        )
      }
    >
      <ul className="bindings">
        {names.map((name) => {
          const choices = connections.filter(
            (c) =>
              c.connector_id === needed[name] &&
              c.status === "active" &&
              (c.shared || c.owner_principal_id === me.principal_id),
          );
          const selectId = `bind-${name}`;
          return (
            <li key={name}>
              <label htmlFor={canBind ? selectId : undefined}>
                <code>{name}</code> <span className="muted">({needed[name]})</span>
              </label>
              {canBind ? (
                <select
                  id={selectId}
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
                <span>{label(bound[name])}</span>
              ) : (
                <Status tone="danger">None yet</Status>
              )}
              {canBind && choices.length === 0 && (
                <span className="muted small bindings-hint">
                  No {needed[name]} connection yet: <a href="/connections">connect one</a>.
                </span>
              )}
            </li>
          );
        })}
      </ul>
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
    </Panel>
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
  const [turningOff, setTurningOff] = useState<string | null>(null);
  const toast = useToast();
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

  async function act(name: string, action: "enable" | "pause" | "resume" | "fire" | "delete"): Promise<boolean> {
    setProblem(null);
    setBusy(`${name}:${action}`);
    try {
      const path = `${base}/${encodeURIComponent(name)}`;
      if (action === "delete") await api.del(path);
      else await api.post(`${path}/${action}`);
      await load();
      return true;
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : err instanceof Error ? err.message : String(err));
      return false;
    } finally {
      setBusy(null);
    }
  }

  const manages = canTurnOn(me.roles);
  return (
    <Panel title="How it starts itself" labelledBy="starts">
      <List label="Triggers">
        {triggerRows(declared, on).map(({ name, declared: d, view }) => (
          <Row
            key={name}
            mark={<span className="row-icon"><Zap size={18} aria-hidden="true" /></span>}
            title={<code>{name}</code>}
            detail={
              <>
                {describeTrigger(d)}.
                {view && checkedText(view) && <> {checkedText(view)}</>}
                {view?.state === "on" && view.next_firings[0] && (
                  <> Next: <span title={exactTime(view.next_firings[0])}>{relativeTime(view.next_firings[0])}</span>.</>
                )}
                {view?.firings[0] && (
                  <>
                    {" "}
                    Last: {firingText(view.firings[0])}
                    {view.firings[0].run_id && (
                      <>
                        {" "}
                        (<a href={`/runs/${encodeURIComponent(view.firings[0].run_id)}`}>its run</a>)
                      </>
                    )}
                    .
                  </>
                )}
                {view && view.state !== "on" && (
                  <span className="trigger-state"> {stateText(view)}</span>
                )}
              </>
            }
            trailing={
              view ? (
                <>
                  <Status tone={view.state === "on" ? "ok" : "neutral"} title={stateText(view)}>
                    {view.state === "on" ? "On" : "Paused"}
                  </Status>
                  {view.state === "on" ? (
                    <>
                      <Button size="sm" onClick={() => act(name, "fire")} disabled={busy !== null}>
                        Fire now
                      </Button>
                      <Button size="sm" onClick={() => act(name, "pause")} disabled={busy !== null}>
                        Pause
                      </Button>
                    </>
                  ) : (
                    <Button size="sm" onClick={() => act(name, "resume")} disabled={busy !== null}>
                      Resume
                    </Button>
                  )}
                  <Button size="sm" variant="quiet" onClick={() => setTurningOff(name)} disabled={busy !== null}>
                    Turn off
                  </Button>
                </>
              ) : manages ? (
                <Button size="sm" variant="primary" onClick={() => act(name, "enable")} disabled={busy !== null}>
                  Turn on, as you
                </Button>
              ) : (
                <span className="muted small">Off. An owner, admin or operator can turn it on.</span>
              )
            }
          />
        ))}
      </List>
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
      <ConfirmDialog
        open={turningOff !== null}
        title={`Turn off ${turningOff ?? ""}?`}
        body={<p>It stops starting this agent. Someone who manages triggers can turn it on again, as themselves.</p>}
        confirmLabel="Turn off"
        busy={busy !== null}
        onConfirm={async () => {
          const ok = turningOff ? await act(turningOff, "delete") : false;
          setTurningOff(null);
          if (ok) toast("Turned off");
        }}
        onCancel={() => setTurningOff(null)}
      />
    </Panel>
  );
}
