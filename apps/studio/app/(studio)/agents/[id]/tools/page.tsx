"use client";

import { Plug } from "lucide-react";
import { useProject } from "@/components/studio/agent-context";
import { ToolList } from "@/components/studio/prd-panel";
import { toolWords } from "@/lib/data";
import { Permissions } from "@/components/studio/approvals/permissions";

/** The agent's tools from its plan, in the plan's plain words (the full Tools tab comes later). */
export default function Page() {
  const project = useProject();
  const tools = project?.draft.prd?.tools;
  return (
    <div className="flex flex-col gap-8">
    <section aria-labelledby="tools-h" className="flex flex-col gap-4">
      <h2 id="tools-h" className="text-xl font-semibold text-text">
        Tools
      </h2>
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
    </section>
    {project ? <Permissions agentId={project.draft.id} /> : null}
    </div>
  );
}
