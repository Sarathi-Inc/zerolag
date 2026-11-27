"use client";

import { useState } from "react";
import Link from "next/link";
import { RefreshCw, Rocket, Undo2 } from "lucide-react";
import type { Deployment } from "@/lib/data";
import { relativeTime } from "@/components/studio/agent-row";
import { CodeSnippet } from "@/components/studio/code-snippet";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { MetricCard } from "@/components/studio/metric-card";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

const KEY = "$AGENT_API_KEY";

function snippets(slug: string, d: Deployment) {
  return {
    api: {
      url: d.endpoints.api,
      language: "bash",
      code: `curl -X POST ${d.endpoints.api} \\\n  -H "Authorization: Bearer ${KEY}" \\\n  -H "Content-Type: application/json" \\\n  -d '{"input": "Hello"}'`,
    },
    mcp: {
      url: d.endpoints.mcp,
      language: "json",
      code: JSON.stringify(
        { mcpServers: { [slug]: { url: d.endpoints.mcp, headers: { Authorization: `Bearer ${KEY}` } } } },
        null,
        2,
      ),
    },
    a2a: {
      url: d.endpoints.a2a,
      language: "bash",
      code: `curl ${d.endpoints.a2a} \\\n  -H "Authorization: Bearer ${KEY}"`,
    },
  };
}

const HELP = {
  api: "Send a message and get the agent's reply over HTTP.",
  mcp: "Add this to an MCP client so it can use the agent as a tool.",
  a2a: "Other agents read this agent card to discover and call it.",
};

function delta(text: string) {
  const up = text.startsWith("+");
  return { direction: up ? ("up" as const) : ("down" as const), text: text.replace(/^[+−-]/, "") };
}

export function DeployPanel({
  deployment,
  onUpdate,
  onRollback,
}: {
  deployment: Deployment;
  onUpdate: () => Promise<void>;
  onRollback: () => Promise<void>;
}) {
  const [confirm, setConfirm] = useState<"update" | "rollback" | null>(null);
  const live = deployment.status === "live";
  const s = snippets(deployment.agentId, deployment);
  const canRollBack = Number(deployment.version.replace(/^v/, "")) > 1;

  return (
    <div className="flex flex-col gap-6">
      <section aria-labelledby="dep-h" className="rounded-card border border-border bg-surface p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h2 id="dep-h" className="text-xl font-semibold text-text">Deployment</h2>
            <p className="mt-2 flex items-center gap-2 text-[15px] font-medium text-text">
              {live ? "Published and live" : "Published, paused"}
              <StatusChip status={live ? "active" : "paused"} />
            </p>
            <p className="mt-1 text-[13px] text-muted">
              Version {deployment.version} · Last updated {relativeTime(deployment.updatedAt)}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            {canRollBack ? (
              <Button variant="secondary" onClick={() => setConfirm("rollback")}>
                <Undo2 aria-hidden="true" /> Roll back
              </Button>
            ) : (
              <Tooltip>
                <TooltipTrigger asChild>
                  <span tabIndex={0} className="inline-flex rounded-button focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none">
                    <Button variant="secondary" disabled className="pointer-events-none">
                      <Undo2 aria-hidden="true" /> Roll back
                    </Button>
                  </span>
                </TooltipTrigger>
                <TooltipContent>Already on the first version</TooltipContent>
              </Tooltip>
            )}
            <Button onClick={() => setConfirm("update")}>
              <RefreshCw aria-hidden="true" /> Update deployment
            </Button>
          </div>
        </div>
      </section>

      <ul aria-label="Deployment metrics" className="grid gap-4 sm:grid-cols-3">
        {deployment.metrics.map((m) => (
          <li key={m.label}>
            <MetricCard label={m.label} value={m.value} delta={m.delta ? { ...delta(m.delta), tone: m.tone } : undefined} />
          </li>
        ))}
      </ul>

      <section aria-labelledby="use-h" className="rounded-card border border-border bg-surface p-5">
        <h2 id="use-h" className="text-xl font-semibold text-text">Use your agent</h2>
        <Tabs defaultValue="api" className="mt-4 gap-4">
          <TabsList className="h-10 w-full sm:w-fit">
            <TabsTrigger value="api" className="sm:px-6">API</TabsTrigger>
            <TabsTrigger value="mcp" className="sm:px-6">MCP</TabsTrigger>
            <TabsTrigger value="a2a" className="sm:px-6">A2A</TabsTrigger>
          </TabsList>
          {(["api", "mcp", "a2a"] as const).map((k) => (
            <TabsContent key={k} value={k} className="flex flex-col gap-3">
              <p className="text-[13px] text-muted">{HELP[k]}</p>
              <p className="break-all font-mono text-[13px] text-text">{s[k].url}</p>
              <CodeSnippet code={s[k].code} language={s[k].language} label={k.toUpperCase()} />
            </TabsContent>
          ))}
        </Tabs>
        <p className="mt-4 text-[13px] text-muted">Prototype — sample data, not connected to a live API.</p>
        <div className="mt-5 border-t border-border pt-4">
          <h3 className="text-[15px] font-semibold text-text">Authentication</h3>
          <p className="mt-1 text-[13px] text-muted">
            Send your key as a bearer token in the Authorization header. Store it in the{" "}
            <code className="font-mono">{KEY}</code> environment variable on your server, and never put it in client-side code.
            Create and revoke keys in <Link href="/settings" className="text-primary underline underline-offset-2">Settings</Link>.
          </p>
        </div>
      </section>

      <ConfirmDialog
        open={confirm === "update"}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Update deployment?"
        description="This publishes your agent's current version. The endpoints stay the same."
        confirmLabel="Update deployment"
        onConfirm={onUpdate}
      />
      <ConfirmDialog
        open={confirm === "rollback"}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Roll back this deployment?"
        description="The live agent goes back to the previous version. Your current work is kept."
        confirmLabel="Roll back"
        destructive
        onConfirm={onRollback}
      />
    </div>
  );
}

export function DeployProgress({ steps, done }: { steps: string[]; done: number }) {
  return (
    <div role="status" aria-live="polite" className="rounded-card border border-border bg-surface p-6">
      <p className="flex items-center gap-2 text-[15px] font-semibold text-text">
        <Rocket className="size-5 text-primary" aria-hidden="true" /> Deploying your agent
      </p>
      <ol className="mt-4 flex flex-col gap-2 text-[15px]">
        {steps.map((label, i) => (
          <li key={label} className={i < done ? "text-text" : "text-muted"}>
            {i < done ? "Done: " : i === done ? "In progress: " : "Waiting: "}
            {label}
          </li>
        ))}
      </ol>
    </div>
  );
}
