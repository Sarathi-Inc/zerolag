"use client";

// The approvals inbox (ADR 0013 §7, #169): each action waiting on a role you hold,
// shown exactly as it would happen, to approve or reject. A decision names the hash of
// what you were shown, so it applies to that action and nothing else.

import { useCallback, useEffect, useState } from "react";
import { ApiError, type ApprovalItem } from "@/lib/api";
import { Check } from "lucide-react";
import { AgentMark } from "@/components/AgentMark";
import { AppShell, useRefreshApprovals } from "@/components/AppShell";
import { Button } from "@/components/Button";
import { CodeBlock } from "@/components/CodeBlock";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { Skeleton } from "@/components/Skeleton";
import { Status } from "@/components/Status";
import { useToast } from "@/components/Toast";
import { exactTime, relativeTime } from "@/lib/time";
import { Session, useSession } from "../session";

export default function Approvals() {
  return (
    <Session>
      <AppShell>
        <Inbox />
      </AppShell>
    </Session>
  );
}

function Inbox() {
  const { api, me } = useSession();
  const [items, setItems] = useState<ApprovalItem[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [deciding, setDeciding] = useState<string | null>(null);
  const toast = useToast();
  const refreshBadge = useRefreshApprovals();

  const load = useCallback(
    () =>
      api
        .get<{ approvals: ApprovalItem[] }>("/v1/approvals")
        .then((r) => setItems(r.approvals))
        .catch((err) =>
          setProblem(
            err instanceof ApiError && err.status === 403
              ? "Approving needs the owner or operator role, and an approver role."
              : err instanceof Error
                ? err.message
                : String(err),
          ),
        ),
    [api],
  );

  useEffect(() => {
    void load();
  }, [load]);

  async function decide(item: ApprovalItem, decision: "approved" | "rejected") {
    setProblem(null);
    setDeciding(`${item.run_id}/${item.instance}`);
    try {
      await api.post(
        `/v1/runs/${encodeURIComponent(item.run_id)}/approvals/${encodeURIComponent(item.instance)}`,
        { decision, payload_hash: item.payload_hash },
      );
      setNotice(`${decision === "approved" ? "Approved" : "Rejected"}: ${item.agent_id}, ${item.node_id}.`);
      toast(decision === "approved" ? "Approved" : "Rejected");
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    } finally {
      setDeciding(null);
    }
    await load();
    refreshBadge();
  }

  return (
    <>
      <PageHeader
        title="Approvals"
        description={
          <>
            Actions waiting on your approver roles
            {me.approver_roles.length ? ` (${me.approver_roles.join(", ")})` : ""}. Each shows exactly what
            will happen if you approve it.
          </>
        }
      />
      {notice && (
        <p role="status" className="sr-only">
          {notice}
        </p>
      )}
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
      {!items && !problem ? (
        <Skeleton label="Loading approvals" rows={2} />
      ) : items?.length === 0 ? (
        <EmptyState title="Nothing waiting for you." />
      ) : (
        <ul className="inbox">
          {(items ?? []).map((item) => {
            const key = `${item.run_id}/${item.instance}`;
            const busy = deciding === key;
            return (
              <li key={key} className="sheet approval">
                <div className="approval-head">
                  <AgentMark id={item.agent_id} />
                  <div className="approval-titles">
                    <h2>
                      {item.agent_id}
                      <span className="run-id">@{item.agent_version}</span>
                    </h2>
                    <p className="muted small">
                      At <code>{item.node_id}</code>, asked by {item.requested_by},{" "}
                      <span title={exactTime(item.started_at)}>{relativeTime(item.started_at)}</span>
                      {item.expires_at && (
                        <>
                          . Expires <span title={exactTime(item.expires_at)}>{relativeTime(item.expires_at)}</span>
                        </>
                      )}
                      .
                    </p>
                  </div>
                  <Status tone="wait">Waiting</Status>
                </div>
                <CodeBlock
                  code={JSON.stringify(item.payload, null, 2)}
                  language="json"
                  wrap
                  label="The action to approve"
                />
                <div className="approval-actions">
                  <Button variant="danger" onClick={() => decide(item, "rejected")} disabled={deciding !== null}>
                    Reject
                  </Button>
                  <a className="small" href={`/runs/${encodeURIComponent(item.run_id)}`}>
                    The run
                  </a>
                  <Button variant="primary" onClick={() => decide(item, "approved")} disabled={deciding !== null}>
                    <Check size={16} aria-hidden="true" />
                    {busy ? "Saving…" : "Approve"}
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </>
  );
}
