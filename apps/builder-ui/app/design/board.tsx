"use client";

import { Plus, Send } from "lucide-react";
import { useState } from "react";
import { AgentMark } from "@/components/AgentMark";
import { Button, ButtonLink } from "@/components/Button";
import { CodeBlock } from "@/components/CodeBlock";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { EmptyState } from "@/components/EmptyState";
import { Field } from "@/components/Field";
import { List, Row } from "@/components/List";
import { PageHeader } from "@/components/PageHeader";
import { Panel } from "@/components/Panel";
import { Skeleton } from "@/components/Skeleton";
import { Status } from "@/components/Status";
import { TabPanel, Tabs } from "@/components/Tabs";
import { ToastProvider, useToast } from "@/components/Toast";

const AGENTS = [
  "big-pdf", "customer-feedback-sentiment", "customer-reply-approval", "customer-reply-webhook",
  "doc-reader", "document-digest", "feedback-sentiment-classifier", "file-echo", "helpdesk-chat",
  "invoice-pdf", "issue-summary-to-slack", "reply-approval", "support-chat", "support-triage",
  "urgent-ticket-triage", "weekly-report",
];
const LONG = "an-agent-whose-name-goes-on-and-on-without-a-single-space-to-break-it-anywhere-at-all-ok";

const YAML = `agent_id: support-triage
version: 3
trigger:
  kind: email
  connector: gmail
steps:
  - id: classify
    model: claude-sonnet-5-5
  - id: reply
    tool: gmail.send
    approval: required`;

export function Board() {
  return (
    <ToastProvider>
      <Contents />
    </ToastProvider>
  );
}

function Contents() {
  const toast = useToast();
  const [theme, setTheme] = useState<"system" | "light" | "dark">("system");
  const [tab, setTab] = useState("spec");
  const [confirm, setConfirm] = useState<null | "short" | "long">(null);
  const [cancelRuns, setCancelRuns] = useState(false);

  const pick = (t: "system" | "light" | "dark") => {
    setTheme(t);
    if (t === "system") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = t;
  };

  return (
    <main className="page design">
      <PageHeader
        title="Design system"
        description="Every Studio component and its variants. Switch the mode to check both."
        actions={
          <Tabs
            prefix="mode"
            label="Colour mode"
            tabs={[
              { id: "system", label: "System" },
              { id: "light", label: "Light" },
              { id: "dark", label: "Dark" },
            ]}
            selected={theme}
            onSelect={(t) => pick(t as "system" | "light" | "dark")}
          />
        }
      />

      <Panel title="Buttons" labelledBy="d-buttons">
        <div className="actions">
          <Button variant="primary">Publish</Button>
          <Button>Run now</Button>
          <Button variant="quiet">Cancel</Button>
          <Button variant="danger">Unpublish</Button>
          <Button variant="primary" disabled>
            Publishing…
          </Button>
          <ButtonLink href="#" variant="primary">
            <Plus size={16} aria-hidden="true" />
            Build an agent
          </ButtonLink>
        </div>
        <div className="actions" style={{ marginBlockStart: 12 }}>
          <Button size="sm" variant="primary">
            Approve
          </Button>
          <Button size="sm">Pause</Button>
          <Button size="sm" variant="danger">
            Reject
          </Button>
          <Button size="sm" onClick={() => toast("Published")}>
            Show a toast
          </Button>
        </div>
      </Panel>

      <Panel title="Status" labelledBy="d-status">
        <div className="actions">
          <Status tone="ok">On</Status>
          <Status tone="ok">Succeeded</Status>
          <Status tone="wait">2 waiting</Status>
          <Status tone="wait">Running</Status>
          <Status tone="danger">Failed</Status>
          <Status tone="neutral">Paused</Status>
          <Status tone="danger">{LONG}</Status>
        </div>
      </Panel>

      <Panel title="Agent marks" description="Drawn from each agent's ID: the same agent looks the same everywhere." labelledBy="d-marks">
        <div className="design-marks">
          {AGENTS.map((id) => (
            <span key={id} className="design-mark" title={id}>
              <AgentMark id={id} />
              <span className="small muted">{id}</span>
            </span>
          ))}
        </div>
        <div className="actions" style={{ marginBlockStart: 16 }}>
          <AgentMark id="support-triage" size={20} />
          <AgentMark id="support-triage" size={28} />
          <AgentMark id="support-triage" size={34} />
          <AgentMark id="support-triage" size={48} />
        </div>
      </Panel>

      <h2>Rows</h2>
      <List label="Agents">
        <Row
          href="#"
          mark={<AgentMark id="support-triage" />}
          title="support-triage"
          detail="v3, published 2 hours ago by alice"
        />
        <Row
          href="#"
          mark={<AgentMark id="customer-reply-approval" />}
          title="customer-reply-approval"
          detail="v1, published yesterday by sam"
          trailing={<Status tone="wait">2 waiting</Status>}
        />
        <Row
          mark={<AgentMark id="gmail" />}
          title="Gmail"
          detail="Connected yesterday"
          trailing={
            <>
              <Status tone="ok">Connected</Status>
              <Button size="sm" variant="quiet">
                Revoke
              </Button>
            </>
          }
        />
        <Row href="#" mark={<AgentMark id={LONG} />} title={LONG} detail={`v12, published just now by ${LONG}`} trailing={<Status tone="danger">Failed</Status>} />
      </List>

      <h2>Empty and loading</h2>
      <EmptyState title="No runs yet. Run an agent from its page." action={<ButtonLink href="#">See agents</ButtonLink>} />
      <div style={{ marginBlockStart: 12 }}>
        <Skeleton label="Loading your agents" rows={3} />
      </div>

      <h2>Fields</h2>
      <Panel>
        <Field label="Describe a new agent" hint="Say what starts it, what it reads, and what it sends.">
          <textarea rows={3} placeholder="When an invoice arrives by email, check it and…" />
        </Field>
        <Field label="Connection name" error="A name is needed: it's how agents refer to it.">
          <input defaultValue="" />
        </Field>
        <Field label="Agent">
          <select defaultValue="support-triage">
            {AGENTS.map((a) => (
              <option key={a}>{a}</option>
            ))}
          </select>
        </Field>
        <Button variant="primary">
          <Send size={16} aria-hidden="true" />
          Send
        </Button>
      </Panel>

      <h2>Tabs and code</h2>
      <Tabs
        prefix="d"
        label="Draft"
        tabs={[
          { id: "spec", label: "Spec" },
          { id: "diff", label: "Changes" },
          { id: "perms", label: "Permissions" },
          { id: "checks", label: "Checks" },
        ]}
        selected={tab}
        onSelect={setTab}
      />
      <div style={{ marginBlockStart: 12 }}>
        <TabPanel prefix="d" id="spec" selected={tab}>
          <CodeBlock code={YAML} language="yaml" label="the spec" />
        </TabPanel>
        {["diff", "perms", "checks"].map((id) => (
          <TabPanel key={id} prefix="d" id={id} selected={tab}>
            <p className="muted">The {id} panel.</p>
          </TabPanel>
        ))}
      </div>

      <h2>Asking before something can&apos;t be undone</h2>
      <div className="actions">
        <Button variant="danger" onClick={() => setConfirm("short")}>
          Unpublish support-triage
        </Button>
        <Button variant="danger" onClick={() => setConfirm("long")}>
          Unpublish the long one
        </Button>
      </div>
      <ConfirmDialog
        open={confirm !== null}
        title={`Unpublish ${confirm === "long" ? LONG : "support-triage"}?`}
        body={<p>Its triggers stop, and nobody can run it until it&apos;s published again.</p>}
        confirmLabel="Unpublish"
        onCancel={() => setConfirm(null)}
        onConfirm={() => {
          setConfirm(null);
          toast("Unpublished");
        }}
      >
        <label>
          <input type="checkbox" checked={cancelRuns} onChange={(e) => setCancelRuns(e.target.checked)} />
          Also cancel its runs that are still going
        </label>
      </ConfirmDialog>
    </main>
  );
}
