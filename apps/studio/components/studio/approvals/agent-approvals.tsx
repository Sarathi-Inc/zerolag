"use client";

import { useEffect, useState } from "react";
import { listApprovals } from "@/lib/approvals";
import { ApprovalCard } from "./approval-card";

/** Approvals this agent is waiting on, shown inline in its Test tab (refreshed every 5 seconds). */
export function AgentApprovals({ agentId }: { agentId: string }) {
  const [ids, setIds] = useState<string[]>([]);
  useEffect(() => {
    let live = true;
    const tick = () =>
      listApprovals("pending").then(
        (all) => live && setIds(all.filter((a) => a.agent_id === agentId).map((a) => a.id)),
        () => {},
      );
    void tick();
    const t = window.setInterval(tick, 5000);
    return () => {
      live = false;
      window.clearInterval(t);
    };
  }, [agentId]);
  if (ids.length === 0) return null;
  return (
    <section aria-label="Waiting for your approval" className="mt-3 flex flex-col gap-3">
      {ids.map((id) => (
        <ApprovalCard key={id} id={id} compact />
      ))}
    </section>
  );
}
