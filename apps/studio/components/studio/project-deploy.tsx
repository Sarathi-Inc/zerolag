"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { Bot, Copy, Download, Hourglass, KeyRound, Webhook, LoaderCircle, Network, RefreshCw, Rocket, Square, Workflow } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  deployProject,
  getProjectDeployment,
  rotateWebhookSecret,
  packageUrl,
  undeployProject,
  type Endpoints,
  type ProjectAgent,
  type ProjectDeployment,
} from "@/lib/data";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { relativeTime } from "./agent-row";
import { CodeSnippet } from "./code-snippet";
import { ConfirmDialog } from "./confirm-dialog";
import { deploySnippets, KEY_VAR, MASKED_KEY, taskSnippets, VERIFY_SNIPPET } from "./deploy-snippets";
import { StatusChip } from "./status-chip";

/** While a deploy is in flight (this page's or another tab's), re-read this often… */
const POLL_MS = 2000;
/** …for this long; then say so calmly instead of polling forever. */
const POLL_CAP_MS = 5 * 60_000;

async function copyText(text: string, what: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast(`${what} copied`);
  } catch {
    toast(`Couldn't copy the ${what.toLowerCase()} — select it and copy it yourself.`);
  }
}

/** The Deploy tab of an agent Zerolag built: deploy it, then call it over REST, MCP and A2A. */
export function ProjectDeploy({ project }: { project: ProjectAgent }) {
  const { draft, build } = project;
  if (draft.status !== "ready" || build?.status !== "ready") return <NotReady project={project} />;
  return <Deployment projectId={draft.id} isTask={draft.prd?.template === "task"} hasMemory={!!draft.prd?.memory} />;
}

function NotReady({ project }: { project: ProjectAgent }) {
  const building = project.draft.status === "building" || project.build?.status === "building";
  return (
    <section
      aria-labelledby="not-ready-h"
      className="mx-auto flex w-full max-w-2xl flex-col items-center rounded-card border border-border bg-surface px-6 py-12 text-center"
    >
      <span className="flex size-12 items-center justify-center rounded-card bg-primary-soft text-primary">
        <Hourglass className="size-6" aria-hidden="true" />
      </span>
      <p className="mt-4 text-[13px] font-medium tracking-wide text-muted uppercase">Deploy</p>
      <h2 id="not-ready-h" className="mt-1 text-xl font-semibold text-text">
        Your agent isn&apos;t ready to deploy yet
      </h2>
      <p className="mt-1 max-w-sm text-[15px] text-muted">
        {building
          ? "Zerolag is still building it. Once its test cases pass, you can deploy it here."
          : "Its last build didn't pass. Once a build passes, you can deploy it here."}
      </p>
      <Button asChild variant="secondary" className="mt-6">
        <Link href={`/agents/new/${project.draft.id}`}>See the build</Link>
      </Button>
    </section>
  );
}

type Busy = "deploy" | "redeploy" | "rotate" | "secret" | null;

function Deployment({ projectId, isTask, hasMemory }: { projectId: string; isTask: boolean; hasMemory: boolean }) {
  const [d, setD] = useState<ProjectDeployment | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [busy, setBusy] = useState<Busy>(null);
  const [error, setError] = useState<string | null>(null);
  // the key made by the last deploy: held only until its dialog closes
  const [newKey, setNewKey] = useState<string | null>(null);
  // a long-running agent's webhook secret, made by the first deploy or a rotation: same rules as the key
  const [newSecret, setNewSecret] = useState<string | null>(null);
  const [secretRotated, setSecretRotated] = useState(false);
  const [confirm, setConfirm] = useState<"redeploy" | "rotate" | "secret" | "stop" | null>(null);
  // the deploy this page started, until it settles (the POST answers before the agent is up)
  const [pending, setPending] = useState<Exclude<Busy, null> | null>(null);
  const pendingRef = useRef<Exclude<Busy, null> | null>(null);
  const [stalled, setStalled] = useState(false);
  const live = useRef(true);

  const load = useCallback(async () => {
    try {
      const next = await getProjectDeployment(projectId);
      if (live.current) {
        setD(next);
        setLoadFailed(false);
        // The deploy this page started has settled: say how, once.
        const started = pendingRef.current;
        if (started && next.status !== "deploying") {
          if (next.status === "running" && !next.error && started === "redeploy") {
            toast("Redeployed — the key is unchanged");
          }
          pendingRef.current = null;
          setPending(null);
        }
      }
    } catch {
      if (live.current) setLoadFailed(true);
    }
  }, [projectId]);

  useEffect(() => {
    live.current = true;
    getProjectDeployment(projectId).then(
      (next) => live.current && setD(next),
      () => live.current && setLoadFailed(true),
    );
    return () => {
      live.current = false;
    };
  }, [projectId]);

  // A deploy in flight (started here or elsewhere): follow it until it settles, for a while.
  const inFlight = d?.status === "deploying" && busy === null;
  useEffect(() => {
    if (!inFlight) return;
    const t = setInterval(() => void load(), POLL_MS);
    const cap = setTimeout(() => {
      clearInterval(t);
      setStalled(true);
    }, POLL_CAP_MS);
    return () => {
      clearInterval(t);
      clearTimeout(cap);
      setStalled(false);
    };
  }, [inFlight, load]);

  async function deploy(kind: "deploy" | "redeploy" | "rotate") {
    setBusy(kind);
    setError(null);
    try {
      const next = await deployProject(projectId, { rotateKey: kind === "rotate" });
      const { apiKey, webhookSecret, ...rest } = next;
      setConfirm(null); // never two dialogs: the confirm goes before the key shows
      setSecretRotated(false);
      pendingRef.current = kind;
      setPending(kind);
      setD(rest);
      if (apiKey) setNewKey(apiKey);
      if (webhookSecret) setNewSecret(webhookSecret);
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't deploy your agent — try again."));
      await load(); // a failed deploy may have changed what is running
    } finally {
      setBusy(null);
    }
  }

  async function rotateSecret() {
    setBusy("secret");
    setError(null);
    try {
      const { webhookSecret, ...rest } = await rotateWebhookSecret(projectId);
      setConfirm(null);
      pendingRef.current = "secret";
      setPending("secret");
      setD(rest);
      if (webhookSecret) {
        setSecretRotated(true);
        setNewSecret(webhookSecret);
      } else {
        setError("Zerolag made a new webhook secret but couldn't show it — rotate it again.");
      }
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't make a new webhook secret — try again."));
      await load();
    } finally {
      setBusy(null);
    }
  }

  async function stop() {
    setError(null);
    try {
      setD(await undeployProject(projectId));
      toast("Your agent is stopped");
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't stop your agent — try again."));
    }
  }

  if (loadFailed && !d) {
    return (
      <Panel>
        <p className="text-[15px] font-medium text-text">Can&apos;t load the deployment right now</p>
        <p className="mt-1 text-[13px] text-muted">Your agent is safe. Check your connection and try again.</p>
        <Button className="mt-5" variant="secondary" onClick={() => void load()}>
          Retry
        </Button>
      </Panel>
    );
  }
  if (!d) {
    return (
      <Panel>
        <p role="status" className="text-[15px] text-muted">
          Checking your deployment…
        </p>
      </Panel>
    );
  }

  // A redeploy or rotation keeps the live page up (the old agent serves until the new one does).
  const restarting = d.status === "deploying" && (pending === "redeploy" || pending === "rotate" || pending === "secret");
  const deploying = busy === "deploy" || (d.status === "deploying" && !restarting);
  const errorLine = error ? (
    <p role="alert" className="mt-3 max-w-md text-[13px] text-danger">
      {error}
    </p>
  ) : null;

  let body: ReactNode;
  if (deploying) {
    body = <Deploying stalled={stalled} />;
  } else if ((d.status === "running" || restarting) && d.endpoints && d.slug) {
    body = (
      <Running
        d={d}
        endpoints={d.endpoints}
        slug={d.slug}
        projectId={projectId}
        busy={busy ?? (restarting ? pending : null)}
        stalled={restarting && stalled}
        error={errorLine}
        onConfirm={setConfirm}
        isTask={isTask}
        hasMemory={hasMemory}
        secretRotated={secretRotated}
      />
    );
  } else if (d.status === "stopped" || d.status === "failed") {
    body = (
      <Panel>
        <span className="flex size-12 items-center justify-center rounded-card bg-surface-muted text-muted">
          <Square className="size-5" aria-hidden="true" />
        </span>
        <h2 className="mt-4 text-xl font-semibold text-text">
          {d.status === "failed" ? "Your agent isn't running" : "Your agent is stopped"}
        </h2>
        <p className="mt-1 max-w-md text-[15px] text-muted">
          {d.status === "failed" && d.error ? `${d.error} ` : ""}
          Its address answers “not found” until you deploy it again. Deploying again keeps the address and gives it a
          new API key.
        </p>
        {errorLine}
        <div className="mt-6 flex flex-wrap justify-center gap-2">
          <Button onClick={() => void deploy("deploy")}>
            <Rocket aria-hidden="true" /> Deploy again
          </Button>
          <DownloadButton projectId={projectId} />
        </div>
      </Panel>
    );
  } else {
    body = <NotDeployed onDeploy={() => void deploy("deploy")} error={errorLine} />;
  }

  return (
    <>
      {body}
      <KeyDialog
        apiKey={newKey}
        webhookSecret={newSecret}
        onDone={() => {
          setNewKey(null);
          setNewSecret(null);
        }}
      />
      <ConfirmDialog
        open={confirm === "secret"}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Rotate the webhook secret?"
        description="Zerolag makes a new secret and restarts the agent with it. Webhooks are signed with the new secret straight away, so update your receiver."
        confirmLabel="Rotate secret"
        destructive
        onConfirm={rotateSecret}
      />
      <ConfirmDialog
        open={confirm === "redeploy"}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Redeploy this agent?"
        description="Zerolag restarts it from its latest build. The address and the API key stay the same; calls in progress may fail for a moment."
        confirmLabel="Redeploy"
        onConfirm={() => deploy("redeploy")}
      />
      <ConfirmDialog
        open={confirm === "rotate"}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Rotate the API key?"
        description="Zerolag makes a new key and restarts the agent with it. The current key stops working straight away, so update everything that uses it."
        confirmLabel="Rotate key"
        destructive
        onConfirm={() => deploy("rotate")}
      />
      <ConfirmDialog
        open={confirm === "stop"}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Stop this agent?"
        description="Its REST, MCP and A2A endpoints stop answering, and its API key stops working. You can deploy it again later at the same address."
        confirmLabel="Stop agent"
        destructive
        onConfirm={stop}
      />
    </>
  );
}

function Panel({ children }: { children: ReactNode }) {
  return (
    <section className="mx-auto flex w-full max-w-2xl flex-col items-center rounded-card border border-border bg-surface px-6 py-12 text-center">
      {children}
    </section>
  );
}

const GETS = [
  { icon: Network, title: "REST API", body: "Send an input, get the agent's reply." },
  { icon: Workflow, title: "MCP server", body: "Use it as a tool from Claude and other MCP clients." },
  { icon: Bot, title: "A2A agent", body: "Other agents discover it from its card and call it." },
];

function NotDeployed({ onDeploy, error }: { onDeploy: () => void; error: ReactNode }) {
  return (
    <section aria-labelledby="deploy-h" className="mx-auto w-full max-w-2xl rounded-card border border-border bg-surface p-6 sm:p-8">
      <span className="flex size-12 items-center justify-center rounded-card bg-primary-soft text-primary">
        <Rocket className="size-6" aria-hidden="true" />
      </span>
      <h2 id="deploy-h" className="mt-4 text-xl font-semibold text-text">
        Deploy your agent
      </h2>
      <p className="mt-1 text-[15px] text-muted">
        It gets one fixed address with three ways in, protected by its own API key.
      </p>
      <ul className="mt-5 grid gap-3 sm:grid-cols-3">
        {GETS.map(({ icon: Icon, title, body }) => (
          <li key={title} className="rounded-input border border-border bg-surface-muted p-3">
            <Icon className="size-4 text-primary" aria-hidden="true" />
            <p className="mt-2 text-[13px] font-semibold text-text">{title}</p>
            <p className="mt-0.5 text-[13px] text-muted">{body}</p>
          </li>
        ))}
      </ul>
      {error}
      <Button className="mt-6" onClick={onDeploy}>
        <Rocket aria-hidden="true" /> Deploy
      </Button>
    </section>
  );
}

const STILL_DEPLOYING = "Still deploying — refresh in a moment.";

function Deploying({ stalled }: { stalled: boolean }) {
  return (
    <Panel>
      <div role="status" className="flex flex-col items-center gap-3">
        <LoaderCircle className="size-6 text-primary motion-safe:animate-spin" aria-hidden="true" />
        <p className="text-[15px] font-medium text-text">Deploying your agent…</p>
        <p className="max-w-xs text-[13px] text-muted">
          {stalled
            ? STILL_DEPLOYING
            : "Zerolag packages it, starts it and checks it answers. The first deploy can take a few minutes."}
        </p>
      </div>
    </Panel>
  );
}

function DownloadButton({ projectId }: { projectId: string }) {
  return (
    <Button asChild variant="secondary">
      <a href={packageUrl(projectId)} download>
        <Download aria-hidden="true" /> Download package
      </a>
    </Button>
  );
}

const ENDPOINTS: { key: keyof Endpoints; name: string; help: string }[] = [
  { key: "rest", name: "REST", help: "POST an input" },
  { key: "mcp", name: "MCP", help: "Streamable HTTP" },
  { key: "a2aCard", name: "A2A card", help: "Public agent card" },
  { key: "a2a", name: "A2A", help: "JSON-RPC message/send" },
];

function Running({
  d,
  endpoints,
  slug,
  projectId,
  busy,
  stalled,
  error,
  onConfirm,
  isTask,
  hasMemory,
  secretRotated,
}: {
  d: ProjectDeployment;
  endpoints: Endpoints;
  slug: string;
  projectId: string;
  busy: Busy;
  stalled: boolean;
  error: ReactNode;
  onConfirm: (c: "redeploy" | "rotate" | "secret" | "stop") => void;
  isTask: boolean;
  hasMemory: boolean;
  secretRotated: boolean;
}) {
  const s = deploySnippets(slug, endpoints, { memory: hasMemory });
  const t = taskSnippets(endpoints);
  const working = busy !== null;
  return (
    <div className="flex flex-col gap-6">
      <section aria-labelledby="live-h" className="rounded-card border border-border bg-surface p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 id="live-h" className="text-xl font-semibold text-text">
                Your agent is live
              </h2>
              <StatusChip status="active" label="Live" />
              {d.version ? <span className="text-[13px] text-muted">Live: v{d.version}</span> : null}
            </div>
            <p className="mt-1 text-[13px] text-muted">
              {d.deployedAt ? `Deployed ${relativeTime(d.deployedAt)}` : "Deployed"} · Anyone with its API key can call it.
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" disabled={working} onClick={() => onConfirm("redeploy")}>
              {busy === "redeploy" ? (
                <LoaderCircle className="motion-safe:animate-spin" aria-hidden="true" />
              ) : (
                <RefreshCw aria-hidden="true" />
              )}{" "}
              Redeploy
            </Button>
            <DownloadButton projectId={projectId} />
            <Button variant="secondary" disabled={working} onClick={() => onConfirm("stop")}>
              <Square aria-hidden="true" /> Stop
            </Button>
          </div>
        </div>
        {busy === "redeploy" || busy === "rotate" || busy === "secret" ? (
          <p role="status" className="mt-3 text-[13px] text-muted">
            {stalled
              ? STILL_DEPLOYING
              : busy === "rotate" || busy === "secret"
                ? `Making a new ${busy === "secret" ? "webhook secret" : "key"} and restarting your agent…`
                : "Redeploying your agent…"}
          </p>
        ) : null}
        {d.status === "running" && d.error ? (
          <p role="alert" className="mt-3 max-w-md text-[13px] text-danger">
            The last deploy didn&apos;t finish: {d.error} Your agent still runs its previous version, with its key.
          </p>
        ) : null}
        {secretRotated && !busy && d.status === "deploying" ? (
          <p role="status" className="mt-3 text-[13px] text-muted">
            The agent restarts with the new secret. Check its status above.
          </p>
        ) : null}
        {error}
      </section>

      <section aria-labelledby="endpoints-h" className="rounded-card border border-border bg-surface p-5">
        <h2 id="endpoints-h" className="text-[15px] font-semibold text-text">
          Endpoints
        </h2>
        <ul className="mt-3 flex flex-col divide-y divide-border">
          {ENDPOINTS.map(({ key, name, help }) => (
            <li key={key} className="flex items-center gap-3 py-2.5 first:pt-0 last:pb-0">
              <div className="min-w-0 flex-1">
                <p className="text-[13px] font-medium text-text">
                  {name} <span className="font-normal text-muted">· {help}</span>
                </p>
                <p data-testid={`endpoint-${key}`} className="mt-0.5 font-mono text-[13px] break-all text-muted">
                  {endpoints[key]}
                </p>
              </div>
              <Button
                variant="tertiary"
                size="icon"
                className="size-8 shrink-0"
                aria-label={`Copy the ${name} endpoint`}
                onClick={() => void copyText(endpoints[key], `${name} endpoint`)}
              >
                <Copy aria-hidden="true" />
              </Button>
            </li>
          ))}
        </ul>
        <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-border pt-4">
          <KeyRound className="size-4 shrink-0 text-muted" aria-hidden="true" />
          <div className="min-w-0 flex-1">
            <p className="text-[13px] font-medium text-text">API key</p>
            <p className="mt-0.5 text-[13px] text-muted">
              <span aria-hidden="true" className="mr-2 font-mono">
                {MASKED_KEY}
              </span>
              Hidden — shown once, when it was made
            </p>
          </div>
          <Button variant="secondary" size="sm" disabled={working} onClick={() => onConfirm("rotate")}>
            Rotate key
          </Button>
        </div>
        {isTask ? (
          <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-border pt-4">
            <Webhook className="size-4 shrink-0 text-muted" aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <p className="text-[13px] font-medium text-text">Webhook secret</p>
              <p className="mt-0.5 text-[13px] text-muted">
                <span aria-hidden="true" className="mr-2 font-mono">
                  whsec_••••••••
                </span>
                Hidden — shown once, when it was made
              </p>
            </div>
            <Button variant="secondary" size="sm" disabled={working} onClick={() => onConfirm("secret")}>
              Rotate webhook secret
            </Button>
          </div>
        ) : null}
      </section>

      <section aria-labelledby="call-h" className="rounded-card border border-border bg-surface p-5">
        <h2 id="call-h" className="text-[15px] font-semibold text-text">
          Call your agent
        </h2>
        <p className="mt-1 text-[13px] text-muted">
          Keep the key in the <code className="font-mono">{KEY_VAR}</code> environment variable on your server — never in
          browser code.
        </p>
        {isTask ? (
          <TaskCalls t={t} />
        ) : (
        <Tabs defaultValue="rest" className="mt-4 gap-4">
          <TabsList className="h-10 w-full sm:w-fit">
            <TabsTrigger value="rest" className="sm:px-6">
              REST
            </TabsTrigger>
            <TabsTrigger value="mcp" className="sm:px-6">
              MCP
            </TabsTrigger>
            <TabsTrigger value="a2a" className="sm:px-6">
              A2A
            </TabsTrigger>
          </TabsList>
          <TabsContent value="rest" className="flex flex-col gap-3">
            <p className="text-[13px] text-muted">Send one input and get the agent&apos;s reply.</p>
            <CodeSnippet code={s.rest} language="bash" label="curl" />
            <p className="text-[13px] text-muted">
              To rate a reply, send <code className="font-mono">POST /v1/runs/&lt;run id&gt;/feedback</code> with{" "}
              <code className="font-mono">{`{"rating": "up" | "down", "correction": "…"}`}</code> to the same address.
              It shows up in your Feedback tab.
            </p>
            {hasMemory ? (
              <p className="text-[13px] text-muted">
                Send each of your users&apos; ids in X-User-Id. Anyone with the key can act as any user, so keep the key
                on your server.
              </p>
            ) : null}
          </TabsContent>
          <TabsContent value="mcp" className="flex flex-col gap-3">
            <p className="text-[13px] text-muted">
              Add this to an MCP client&apos;s config (for example a project&apos;s <code className="font-mono">.mcp.json</code>)
              to use the agent as a tool.
            </p>
            <CodeSnippet code={s.mcp} language="json" label="MCP config" />
            <p className="text-[13px] text-muted">
              Calling it with raw <code className="font-mono">curl</code>? MCP needs the header{" "}
              <code className="font-mono">Accept: application/json, text/event-stream</code>.
            </p>
          </TabsContent>
          <TabsContent value="a2a" className="flex flex-col gap-3">
            <p className="text-[13px] text-muted">
              Other agents read this public card to discover the agent, then call it at its A2A endpoint with the key.
            </p>
            <CodeSnippet code={s.a2aCard} language="bash" label="Agent card" />
            <CodeSnippet code={s.a2a} language="bash" label="message/send" />
          </TabsContent>
        </Tabs>
        )}
      </section>
    </div>
  );
}

/** How to run tasks on a deployed long-running agent, and check its webhooks. */
function TaskCalls({ t }: { t: ReturnType<typeof taskSnippets> }) {
  return (
    <Tabs defaultValue="rest" className="mt-4 gap-4">
      <TabsList className="h-10 w-full sm:w-fit">
        <TabsTrigger value="rest" className="sm:px-6">
          REST
        </TabsTrigger>
        <TabsTrigger value="webhooks" className="sm:px-6">
          Webhooks
        </TabsTrigger>
        <TabsTrigger value="mcp" className="sm:px-6">
          MCP
        </TabsTrigger>
        <TabsTrigger value="a2a" className="sm:px-6">
          A2A
        </TabsTrigger>
      </TabsList>
      <TabsContent value="rest" className="flex flex-col gap-3">
        <p className="text-[13px] text-muted">
          Start a task and the agent answers at once with a task id. It keeps working, and you poll for the result or
          watch it live.
        </p>
        <CodeSnippet code={t.startResearch} language="bash" label="Start a task" />
        <CodeSnippet code={t.startBatch} language="bash" label="Start a batch" />
        <CodeSnippet code={t.poll} language="bash" label="Check on it" />
        <CodeSnippet code={t.stream} language="bash" label="Watch it live" />
        <p className="text-[13px] text-muted">
          If the connection drops, send the id of the last event you saw as <code className="font-mono">Last-Event-ID</code>{" "}
          to carry on from there.
        </p>
        <CodeSnippet code={t.cancel} language="bash" label="Stop it" />
      </TabsContent>
      <TabsContent value="webhooks" className="flex flex-col gap-3">
        <p className="text-[13px] text-muted">
          Add a <code className="font-mono">webhook_url</code> (a public https address) when you start a task, and the
          agent calls it when the task ends. Check each message&apos;s signature with the webhook secret before you trust
          it.
        </p>
        <CodeSnippet code={VERIFY_SNIPPET} language="python" label="Verify a webhook" />
      </TabsContent>
      <TabsContent value="mcp" className="flex flex-col gap-3">
        <p className="text-[13px] text-muted">
          The MCP server has three tools: <code className="font-mono">start_task</code>,{" "}
          <code className="font-mono">get_task</code> and <code className="font-mono">cancel_task</code>.{" "}
          <code className="font-mono">start_task</code> answers at once with a task id; poll it with{" "}
          <code className="font-mono">get_task</code>. Point an MCP client at the MCP endpoint above with the key as a
          bearer token.
        </p>
      </TabsContent>
      <TabsContent value="a2a" className="flex flex-col gap-3">
        <p className="text-[13px] text-muted">
          Send <code className="font-mono">message/send</code> to the A2A endpoint with the key. The message text is the
          task&apos;s input, and the A2A task id is the task id. <code className="font-mono">message/send</code> answers at once with the task; <code className="font-mono">message/stream</code> streams it;{" "}
          <code className="font-mono">tasks/get</code> reads it. An A2A push notification URL becomes the task&apos;s webhook, signed with the webhook secret.
        </p>
      </TabsContent>
    </Tabs>
  );
}

/** Shows a newly made key and/or webhook secret once. It can only be closed on purpose, after copying. */
function KeyDialog({
  apiKey,
  webhookSecret,
  onDone,
}: {
  apiKey: string | null;
  webhookSecret: string | null;
  onDone: () => void;
}) {
  const open = apiKey !== null || webhookSecret !== null;
  const title = apiKey !== null ? "Your agent's API key" : "Your agent's webhook secret";
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onDone()}>
      <DialogContent
        className="sm:max-w-lg"
        showCloseButton={false}
        onInteractOutside={(e) => e.preventDefault()}
        onEscapeKeyDown={(e) => e.preventDefault()}
      >
        <DialogHeader>
          <DialogTitle className="text-xl font-semibold">{title}</DialogTitle>
          <DialogDescription>
            Copy {apiKey !== null && webhookSecret !== null ? "them" : "it"} now — you won&apos;t see{" "}
            {apiKey !== null && webhookSecret !== null ? "them" : "it"} again.
            {apiKey !== null ? " Send the key as a bearer token; if you lose it, rotate the key." : ""}
            {webhookSecret !== null ? " The secret signs the webhooks the agent sends; if you lose it, rotate it." : ""}
          </DialogDescription>
        </DialogHeader>
        {apiKey !== null ? <SecretRow label="API key" value={apiKey} /> : null}
        {webhookSecret !== null ? <SecretRow label="Webhook secret" value={webhookSecret} /> : null}
        <DialogFooter>
          <Button onClick={onDone}>I&apos;ve saved {apiKey !== null && webhookSecret !== null ? "them" : "it"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function SecretRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex gap-2">
      <Input
        readOnly
        aria-label={label}
        value={value}
        className="font-mono text-[13px]"
        onFocus={(e) => e.currentTarget.select()}
      />
      <Button variant="secondary" onClick={() => void copyText(value, label)}>
        <Copy aria-hidden="true" /> Copy
      </Button>
    </div>
  );
}
