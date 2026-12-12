"use client";

import type { MemoryPlan } from "@/lib/data";
import { MemorySection } from "@/components/studio/prd-panel";

export const REMEMBERS_TITLE = "Remembers each of its users";

const ENDPOINTS: { call: string; what: string }[] = [
  { call: "GET /v1/users/{user_id}/memory", what: "List what the agent remembers about one user." },
  { call: "DELETE /v1/users/{user_id}/memory/{memory_id}", what: "Forget one thing." },
  { call: "DELETE /v1/users/{user_id}", what: "Delete everything about that user: memory, conversations and runs." },
];

/** Setup's "Remembers each of its users" (a chat agent's per-user memory, so "Memory" keeps one
 *  meaning): the plan's memory section and the endpoints that manage a user's data. */
export function AgentMemoryView({ memory, template }: { memory: MemoryPlan | null | undefined; template?: string }) {
  return (
    <section aria-labelledby="agent-memory-h" className="min-w-0">
      <h2 id="agent-memory-h" className="text-xl font-semibold text-text">
        {REMEMBERS_TITLE}
      </h2>
      <div className="mt-4 rounded-card border border-border bg-surface p-5">
        {memory ? (
          <>
            <p className="text-[15px] text-muted">This agent remembers each of its users across conversations:</p>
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
          <p className="text-[15px] text-muted">
            {template === "io" || template === "task"
              ? "Memory is for chat agents."
              : "This agent doesn't remember its users. Ask the builder to add memory."}
          </p>
        )}
      </div>
    </section>
  );
}
