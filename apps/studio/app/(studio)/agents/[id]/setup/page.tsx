"use client";

import { Plug } from "lucide-react";
import { toolWords, type Prd } from "@/lib/data";
import { useAgent, useIsCollaborator, useProject, useRefreshAgent } from "@/components/studio/agent-context";
import { AgentMemoryView } from "@/components/studio/agent-memory";
import { AgentKnowledge } from "@/components/studio/knowledge/agent-knowledge";
import { AgentSkills } from "@/components/studio/skills/agent-skills";
import { ToolList } from "@/components/studio/prd-panel";
import { ProjectAbout, TEMPLATE_PLAIN } from "@/components/studio/project-overview";
import { TemplateRebuild } from "@/components/studio/project-versions";

function Section({ id, title, children }: { id: string; title: string; children: React.ReactNode }) {
  return (
    <section aria-labelledby={id} className="min-w-0">
      <h2 id={id} className="text-xl font-semibold text-text">
        {title}
      </h2>
      <div className="mt-4">{children}</div>
    </section>
  );
}

/** The agent's tools from its plan, in plain words. Read-only: what may run without asking is
 *  decided in Approvals. */
function ToolsSection({ tools }: { tools: Prd["tools"] | undefined }) {
  return (
    <Section id="tools-h" title="Tools">
      <div className="flex gap-4 rounded-card border border-border bg-surface p-5">
        <span aria-hidden="true" className="flex size-10 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary">
          <Plug className="size-5" />
        </span>
        <div className="min-w-0 flex-1 text-[15px] leading-6 text-text">
          {toolWords(tools).length ? (
            <>
              <p className="mb-2 text-[13px] text-muted">From the agent&apos;s plan. Every call goes through Zerolag&apos;s tool gateway.</p>
              <ToolList tools={tools} label="Agent tools" />
            </>
          ) : (
            <p className="text-muted">This agent doesn&apos;t use any tools.</p>
          )}
        </div>
      </div>
    </Section>
  );
}

/** A sample agent (UI kit, sweep) has no plan: what it is, from its fixture. */
function SamplePage() {
  const agent = useAgent();
  return (
    <Section id="about-h" title="About this agent">
      <dl className="flex flex-col gap-5 rounded-card border border-border bg-surface p-5">
        <div className="flex flex-col gap-1">
          <dt className="text-xs font-medium tracking-[0.08em] text-muted uppercase">Job</dt>
          <dd className="text-[15px] leading-6 text-text">{agent.description}</dd>
        </div>
        <div className="flex flex-col gap-1">
          <dt className="text-xs font-medium tracking-[0.08em] text-muted uppercase">Type</dt>
          <dd className="text-[15px] leading-6 text-text">{TEMPLATE_PLAIN[agent.template]}</dd>
        </div>
        <div className="flex flex-col gap-1">
          <dt className="text-xs font-medium tracking-[0.08em] text-muted uppercase">Model</dt>
          <dd className="text-[15px] leading-6 text-text">{agent.model}</dd>
        </div>
      </dl>
    </Section>
  );
}

// Setup: the plan, the knowledge it reads (with its switches), its tools, whether a chat agent
// remembers each of its users, and the offer to rebuild on the latest template. Spend lives in
// Usage; what may run without asking lives in Approvals.
export default function Page() {
  const project = useProject();
  const refresh = useRefreshAgent();
  const collaborator = useIsCollaborator();
  if (!project) return <SamplePage />;
  const prd = project.draft.prd;
  return (
    <div className="flex flex-col gap-10">
      <TemplateRebuild projectId={project.draft.id} onDone={refresh} />
      <ProjectAbout project={project} />
      <Section id="knowledge-h" title="Knowledge it reads">
        <AgentKnowledge level={3} readOnly={collaborator} />
      </Section>
      <Section id="skills-h" title="Skills">
        <AgentSkills agentId={project.draft.id} pins={prd?.skills ?? []} canEdit={!collaborator && !!prd} employee={false} onChanged={refresh} />
      </Section>
      <ToolsSection tools={prd?.tools} />
      {prd?.template === "chat" ? <AgentMemoryView memory={prd.memory} template="chat" /> : null}
    </div>
  );
}
