"use client";

import { Brain } from "lucide-react";
import type { MemoryPlan } from "@/lib/data";
import { useProject } from "@/components/studio/agent-context";
import { MemorySection } from "@/components/studio/prd-panel";

const ENDPOINTS: { call: string; what: string }[] = [
  { call: "GET /v1/users/{user_id}/memory", what: "List what the agent remembers about one user." },
  { call: "DELETE /v1/users/{user_id}/memory/{memory_id}", what: "Forget one thing." },
  { call: "DELETE /v1/users/{user_id}", what: "Delete everything about that user: memory, conversations and runs." },
];

/** The Memory tab: the plan's memory section and the endpoints that manage a user's data. */
export function AgentMemoryView({ memory, template }: { memory: MemoryPlan | null | undefined; template?: string }) {
  return (
    <section
      aria-labelledby="agent-memory-h"
      className="mx-auto w-full max-w-2xl rounded-card border border-border bg-surface px-6 py-8 sm:px-10"
    >
      <span className="flex size-12 items-center justify-center rounded-card bg-primary-soft text-primary">
        <Brain className="size-6" aria-hidden="true" />
      </span>
      <h2 id="agent-memory-h" className="mt-4 text-xl font-semibold text-text">
        Memory
      </h2>
      {memory ? (
        <>
          <p className="mt-3 text-[15px] text-muted">This agent remembers each of its users across conversations:</p>
          <div className="mt-3">
            <MemorySection memory={memory} />
          </div>
          <p className="mt-6 text-[15px] text-text">
            Send an <code className="font-mono text-[13px]">X-User-Id</code> header to say whose conversation it is.
            Manage a user&apos;s data with:
          </p>
          <ul className="mt-2 flex flex-col gap-3" aria-label="Memory endpoints">
            {ENDPOINTS.map((e) => (
              <li key={e.call} className="flex flex-col gap-0.5">
                <code className="font-mono text-[13px] text-text">{e.call}</code>
                <span className="text-[13px] text-muted">{e.what}</span>
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p className="mt-3 text-[15px] text-muted">
          {template === "io" || template === "task"
            ? "Memory is for chat agents."
            : "This agent doesn't remember its users. Ask the builder to add memory."}
        </p>
      )}
    </section>
  );
}

export function AgentMemory() {
  const project = useProject();
  return <AgentMemoryView memory={project?.draft.prd?.memory} template={project?.draft.prd?.template} />;
}
