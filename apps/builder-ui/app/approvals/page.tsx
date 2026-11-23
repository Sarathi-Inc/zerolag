"use client";

// The approvals inbox (ADR 0013 §7, #169): each action waiting on a role you hold,
// shown exactly as it would happen, to approve or reject. A decision names the hash of
// what you were shown, so it applies to that action and nothing else.

import { useCallback, useEffect, useState } from "react";
import { ApiError, type ApprovalItem } from "@/lib/api";
import { Header } from "../header";
import { Session, useSession } from "../session";

export default function Approvals() {
  return (
    <Session>
      <Header />
      <main className="page">
        <Inbox />
      </main>
    </Session>
  );
}

function Inbox() {
  const { api, me } = useSession();
  const [items, setItems] = useState<ApprovalItem[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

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
    try {
      await api.post(
        `/v1/runs/${encodeURIComponent(item.run_id)}/approvals/${encodeURIComponent(item.instance)}`,
        { decision, payload_hash: item.payload_hash },
      );
      setNotice(`${decision === "approved" ? "Approved" : "Rejected"}: ${item.agent_id}, ${item.node_id}.`);
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    }
    await load();
  }

  return (
    <section>
      <h1>Approvals</h1>
      <p className="muted">
        Actions waiting on your approver roles
        {me.approver_roles.length ? ` (${me.approver_roles.join(", ")})` : ""}. Each shows exactly
        what will happen if you approve it.
      </p>
      {notice && <p role="status">{notice}</p>}
      {problem && <p role="alert">{problem}</p>}
      {!items && !problem ? (
        <p aria-busy="true">Loading…</p>
      ) : items?.length === 0 ? (
        <p>Nothing is waiting on you.</p>
      ) : (
        <ul className="inbox">
          {(items ?? []).map((item) => (
            <li key={`${item.run_id}/${item.instance}`}>
              <div className="row">
                <strong>
                  {item.agent_id}@{item.agent_version}: {item.node_id}
                </strong>
                <span className="muted small">
                  asked by {item.requested_by} · {new Date(item.started_at).toLocaleString()}
                  {item.expires_at ? ` · expires ${new Date(item.expires_at).toLocaleString()}` : ""}
                </span>
              </div>
              <pre className="yaml" aria-label="The action to approve">
                {JSON.stringify(item.payload, null, 2)}
              </pre>
              <div className="row">
                <a className="small" href={`/runs/${encodeURIComponent(item.run_id)}`}>
                  The run
                </a>
                <span>
                  <button onClick={() => decide(item, "rejected")}>Reject</button>{" "}
                  <button className="primary" onClick={() => decide(item, "approved")}>
                    Approve
                  </button>
                </span>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
