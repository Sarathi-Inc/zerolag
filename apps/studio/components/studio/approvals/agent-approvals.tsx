"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { listApprovals } from "@/lib/approvals";
import { ApprovalCard } from "./approval-card";

/** In the Try page of an agent shared with the person: their own session waits on an approval of
 *  theirs, answered on their Approvals page. */
export const SHARED_APPROVAL_LINE = "This step needs an approval in your Approvals page.";

/** Approvals this agent is waiting on, shown inline in its Try tab (refreshed every 5 seconds).
 *  `shared`: the agent is shared with the person for use; a plain line points to their own
 *  Approvals page instead of the cards. */
export function AgentApprovals({ agentId, shared = false }: { agentId: string; shared?: boolean }) {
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
  if (shared) return <SharedApprovalLine />;
  return (
    <section aria-label="Waiting for your approval" className="mt-3 flex flex-col gap-3">
      {ids.map((id) => (
        <ApprovalCard key={id} id={id} compact />
      ))}
    </section>
  );
}

export function SharedApprovalLine() {
  return (
    <p role="status" className="mt-3 rounded-card border border-border bg-surface-muted px-4 py-3 text-[14px] text-text">
      {SHARED_APPROVAL_LINE}{" "}
      <Link href="/approvals" className="font-medium text-primary-ink hover:underline">
        Open Approvals
      </Link>
    </p>
  );
}
