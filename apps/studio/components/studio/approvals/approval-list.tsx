"use client";

import { useEffect, useState } from "react";
import { CheckCheck } from "lucide-react";
import { errorMessage } from "@/lib/api";
import { EMPTY_PENDING, STATUS_WORDS, askedWhile, listApprovals, type Approval } from "@/lib/approvals";
import { EmptyState } from "@/components/studio/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";
import { ApprovalCard } from "./approval-card";

type Tab = "pending" | "history";

export function ApprovalList() {
  const [tab, setTab] = useState<Tab>("pending");
  const [items, setItems] = useState<Approval[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    listApprovals(tab === "pending" ? "pending" : "all").then(
      (all) => {
        if (!live) return;
        setItems(tab === "pending" ? all : all.filter((a) => a.status !== "pending"));
        setError(null);
      },
      (e) => {
        if (!live) return;
        setItems([]);
        setError(errorMessage(e));
      },
    );
    return () => {
      live = false;
    };
  }, [tab]);

  const choose = (t: Tab) => {
    setItems(null);
    setTab(t);
  };

  return (
    <div className="flex flex-col gap-4">
      <div role="tablist" aria-label="Approvals" className="flex gap-1 border-b border-border">
        {(["pending", "history"] as const).map((t) => (
          <button
            key={t}
            role="tab"
            type="button"
            aria-selected={tab === t}
            onClick={() => choose(t)}
            className={cn(
              "-mb-px h-10 border-b-2 px-4 text-[15px] font-medium outline-none focus-visible:ring-2 focus-visible:ring-primary",
              tab === t ? "border-primary text-primary-ink" : "border-transparent text-muted hover:text-text",
            )}
          >
            {t === "pending" ? "Pending" : "History"}
          </button>
        ))}
      </div>
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      {items === null ? (
        <Skeleton className="h-40 w-full" />
      ) : items.length === 0 ? (
        <EmptyState
          icon={CheckCheck}
          title={tab === "pending" ? EMPTY_PENDING : "No past approvals."}
          body={tab === "pending" ? "When an agent needs your OK, it shows up here." : "Decided approvals show up here."}
        />
      ) : tab === "pending" ? (
        <div className="flex flex-col gap-4">
          {items.map((a) => (
            <ApprovalCard key={a.id} id={a.id} />
          ))}
        </div>
      ) : (
        <ul className="flex flex-col gap-3">
          {items.map((a) => (
            <HistoryRow key={a.id} a={a} />
          ))}
        </ul>
      )}
    </div>
  );
}

function HistoryRow({ a }: { a: Approval }) {
  const [open, setOpen] = useState(false);
  return (
    <li>
              <details className="rounded-card border border-border bg-surface" onToggle={(e) => setOpen(e.currentTarget.open)}>
                <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2 px-4 py-3 text-[15px] text-text">
                  <span>
                    {a.agent_name} · {a.item_count} {a.item_count === 1 ? "action" : "actions"}
                    {a.source ? ` · ${a.source}` : ""}
                    {a.requestedByEmail ? ` · ${askedWhile(a.requestedByEmail)}` : ""}
                  </span>
                  <span className="text-[13px] text-muted">{STATUS_WORDS[a.status]}</span>
                </summary>
                <div className="p-3">{open ? <ApprovalCard id={a.id} /> : null}</div>
              </details>
    </li>
  );
}
