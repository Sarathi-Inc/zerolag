"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { Markdown } from "../markdown";
import { ResultBody } from "@/components/studio/result-body";
import {
  EMPLOYEE_SUGGESTS,
  EMPLOYEE_TITLE,
  createEmployee,
  currentStep,
  employeeButton,
  finalAnswerJob,
  planFinished,
  planSteps,
  projectHref,
  str,
  type EmployeeBody,
  type Job,
  type Msg,
} from "@/lib/assistant";
import { Button } from "@/components/ui/button";
import { ApprovalCard } from "@/components/studio/approvals/approval-card";
import { OWNER_APPROVES } from "@/lib/employees";
import { MemoryMessage } from "@/components/studio/memory/memory-message";
import { RunDetail } from "@/components/studio/browser/run-detail";
import { RateRun } from "@/components/studio/rate-run";
import { cn } from "@/lib/utils";

/** `finished`: the plan's job gave its answer, so every step shows done and none as current. */
export function PlanCard({ steps, current: marked, finished = false }: { steps: string[]; current: number; finished?: boolean }) {
  const current = finished ? steps.length + 1 : marked;
  return (
    <div className="rounded-card border border-border bg-surface p-4" data-finished={finished ? "true" : undefined}>
      <p className="text-[13px] font-medium text-muted">{finished ? "Plan · Done" : "Plan"}</p>
      <ol className="mt-2 flex flex-col gap-1.5">
        {steps.map((s, i) => (
          <li
            key={i}
            data-current={i + 1 === current ? "true" : undefined}
            aria-current={i + 1 === current ? "step" : undefined}
            className={cn(
              "flex gap-2 rounded-input px-2 py-1 text-[15px]",
              i + 1 === current ? "bg-surface-muted font-medium text-text" : i + 1 < current ? "text-muted" : "text-text",
            )}
          >
            <span className="w-5 shrink-0 text-muted">{i + 1}.</span>
            <span className="min-w-0 break-words">{s}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}

export function EmployeeCardView({
  body,
  creating,
  dismissed = false,
  onCreate,
  onDismiss,
  title = EMPLOYEE_TITLE,
}: {
  title?: string;
  body: EmployeeBody;
  creating: boolean;
  dismissed?: boolean;
  onCreate: () => void;
  onDismiss: () => void;
}) {
  const btn = employeeButton(body, creating);
  if (dismissed) return null;
  return (
    <div className="rounded-card border border-border bg-surface p-4">
      <p className="text-[13px] font-medium text-muted">{title}</p>
      <p className="mt-1 text-[17px] font-semibold text-text">{body.name}</p>
      {body.why ? <p className="mt-1 text-[15px] text-muted">{body.why}</p> : null}
      {body.request ? (
        <div className="mt-3 rounded-input bg-surface-muted px-3 py-2">
          <p className="text-[13px] text-muted">{EMPLOYEE_SUGGESTS}</p>
          <p className="mt-0.5 text-[15px] break-words whitespace-pre-wrap text-text">{body.request}</p>
        </div>
      ) : null}
      <div className="mt-3 flex gap-2">
        <Button onClick={onCreate} disabled={btn.disabled}>
          {btn.label}
        </Button>
        {!body.project_id ? (
          <Button variant="tertiary" onClick={onDismiss} disabled={creating}>
            Not now
          </Button>
        ) : null}
      </div>
    </div>
  );
}

/** The suggestion to make the work an AI employee, with Create (or Open once it exists). */
export function EmployeeCard({ msg, title }: { msg: Msg; title?: string }) {
  const router = useRouter();
  const [creating, setCreating] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const [projectId, setProjectId] = useState<string | undefined>(str(msg.body.project_id) || undefined);
  const body: EmployeeBody = {
    name: str(msg.body.name),
    why: str(msg.body.why),
    request: str(msg.body.request),
    project_id: projectId,
  };
  async function create() {
    if (projectId) return router.push(projectHref(projectId));
    if (creating) return;
    setCreating(true);
    try {
      const r = await createEmployee(msg.id);
      setProjectId(r.project_id);
      router.push(projectHref(r.project_id));
    } catch (e) {
      setCreating(false);
      toast(errorMessage(e, "Couldn't create that — try again."));
    }
  }
  return (
    <EmployeeCardView
      title={title}
      body={body}
      creating={creating}
      dismissed={dismissed}
      onCreate={() => void create()}
      onDismiss={() => setDismissed(true)}
    />
  );
}

/** Where an AI employee's answers are rated: set only in an employee's threads, never the Assistant's. */
export interface RateTarget {
  /** the employee's project (agent) id */
  projectId: string;
  /** the employee's chat, or a routine's thread */
  from: "chat" | "routine";
  /** the thread's current job: its answer gets thumbs once it is done */
  job: Job | null;
  /** the person's own thread with an AI employee shared with them */
  shared?: boolean;
}

/** An approval in a collaborator's own conversation: only the owner can open or answer it, so
 *  the card's own words show ("Waiting for the owner to approve."). */
export function HeldForOwner({ text }: { text: string }) {
  return (
    <p role="status" className="rounded-card border border-border bg-surface px-4 py-3 text-[15px] text-muted">
      {text || OWNER_APPROVES}
    </p>
  );
}

/** One chat message, by kind. Ids and addresses are never shown: cards load by id themselves.
 *  With `rate` (an AI employee's thread), a finished job's final answer gets the thumbs.
 *  `ownerApproves`: a collaborator reads it, and approvals belong to the owner. */
export function MessageView({ msg, all, rate, ownerApproves = false }: { msg: Msg; all: Msg[]; rate?: RateTarget; ownerApproves?: boolean }) {
  switch (msg.kind) {
    case "plan":
      return <PlanCard steps={planSteps(msg)} current={currentStep(all, msg)} finished={planFinished(all, msg)} />;
    case "progress":
      return <p className="px-1 text-[13px] text-muted">{str(msg.body.text)}</p>;
    case "approval":
      if (ownerApproves) return <HeldForOwner text={str(msg.body.text)} />;
      return str(msg.body.approval_id) ? <ApprovalCard id={str(msg.body.approval_id)} compact /> : null;
    case "browser":
      return str(msg.body.run_id) ? <RunDetail id={str(msg.body.run_id)} onBack={() => {}} embedded /> : null;
    case "employee":
      return <EmployeeCard msg={msg} />;
    case "memory":
      return <MemoryMessage body={msg.body} />;
    case "error":
      return (
        <p role="alert" className="text-[15px] text-danger">
          {str(msg.body.text)}
        </p>
      );
    case "question":
      // Only Delegate asks; an AI employee's chat shows one as plain text all the same.
      return <Markdown text={str(msg.body.text)} />;
    case "result": {
      const runId = rate ? finalAnswerJob(msg, all, rate.job) : null;
      const text = (
        <div>
          <ResultBody msg={msg} />
        </div>
      );
      if (!rate || !runId) return text;
      return (
        <div className="flex flex-col gap-1">
          {text}
          <RateRun key={runId} projectId={rate.projectId} runId={runId} from={rate.from} shared={rate.shared} />
        </div>
      );
    }
    default:
      if (msg.role === "user")
        return (
          <div className="ml-auto max-w-[85%] rounded-card bg-surface-muted px-4 py-2.5 text-[15px] whitespace-pre-wrap text-text">
            {str(msg.body.text)}
          </div>
        );
      return <Markdown text={str(msg.body.text)} />;
  }
}
