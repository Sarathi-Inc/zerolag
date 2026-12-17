import { describe, expect, it, vi } from "vitest";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => createElement("a", { href, ...rest }, children),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: () => {} }) }));
vi.mock("sonner", () => ({ toast: () => {} }));

import { EmployeeThreadList, HandoffThreadBar, threadEntries, traceCloseHref } from "@/components/studio/employee/employee-chat";
import { ChainLine } from "@/components/studio/approvals/approval-card";
import { whoText } from "@/components/studio/project-feedback";
import { HANDOFF_THREAD_NOTE, askedBy, canMessage, handoffHref, runHref, traceHref, type RoutineRun } from "@/lib/employees";

const run = (over: Partial<RoutineRun>): RoutineRun => ({
  job_id: "j1",
  routine_id: null,
  routine_name: "Asked by Lead",
  thread_id: "th_h",
  status: "done",
  steps: 1,
  spent_usd: "0.01",
  started_at: "2026-12-17T10:00:00Z",
  ended_at: null,
  ...over,
});
const asked = run({ title: "Find three sources", handoff: { from: "Lead", root_job_id: "job_root" } });

describe("Asked by other agents", () => {
  it("names who asked", () => {
    expect(askedBy("Lead")).toBe("Asked by Lead");
  });

  it("lists hand-off runs in their own section, labelled with who asked", () => {
    const entries = threadEntries("th_chat", [], [asked]);
    expect(entries).toContainEqual(
      expect.objectContaining({ id: "th_h", label: "Find three sources", asked: "Asked by Lead", rootJobId: "job_root" }),
    );
    const out = renderToStaticMarkup(createElement(EmployeeThreadList, { projectId: "prj_1", entries, current: "th_chat" }));
    expect(out).toContain("Asked by other agents");
    expect(out).toContain("Asked by Lead");
    expect(out).toContain("Find three sources");
    expect(out).toContain(`href="${handoffHref("prj_1", "th_h").replace(/&/g, "&amp;")}"`);
    expect(out).not.toContain("From outside");
  });

  it("has no section without hand-off runs", () => {
    const entries = threadEntries("th_chat", [], [run({ outside: true, title: "Outside", routine_name: "From outside · Zapier", thread_id: "th_o" })]);
    const out = renderToStaticMarkup(createElement(EmployeeThreadList, { projectId: "prj_1", entries, current: "th_chat" }));
    expect(out).not.toContain("Asked by other agents");
    expect(out).toContain("From outside");
  });

  it("opens a hand-off's thread read-only, with a link to its task's hand-offs", () => {
    expect(handoffHref("prj_1", "th_h")).toBe("/agents/prj_1?thread=th_h&handoff=1");
    expect(runHref("prj_1", asked)).toBe(handoffHref("prj_1", "th_h"));
    expect(canMessage("th_h", "th_chat")).toBe(false);
    const bar = renderToStaticMarkup(createElement(HandoffThreadBar, { projectId: "prj_1", rootJobId: "job_root" }));
    expect(bar).toContain(HANDOFF_THREAD_NOTE);
    expect(bar).toContain("Hand-offs");
    expect(bar).toContain(`href="${traceHref("prj_1", "job_root")}"`);
    expect(traceHref("prj_1", "job_root")).toBe("/agents/prj_1?trace=job_root");
  });

  it("opens the trace over the hand-off's thread, so Close returns to it", () => {
    const href = traceHref("prj_1", "job_root", "th_h");
    expect(href).toBe("/agents/prj_1?thread=th_h&handoff=1&trace=job_root");
    const bar = renderToStaticMarkup(createElement(HandoffThreadBar, { projectId: "prj_1", rootJobId: "job_root", threadId: "th_h" }));
    expect(bar).toContain(`href="${href.replace(/&/g, "&amp;")}"`);
    const q = new URL(href, "http://x").searchParams;
    expect(traceCloseHref("prj_1", q.get("thread"), q.get("handoff") === "1")).toBe(handoffHref("prj_1", "th_h"));
  });

  it("shows no trace link when the hand-off is gone", () => {
    const gone = threadEntries(null, [], [run({ title: "x", handoff: { from: "Lead", root_job_id: null } })]);
    expect(gone[0].rootJobId).toBeNull();
    const bar = renderToStaticMarkup(createElement(HandoffThreadBar, { projectId: "prj_1", rootJobId: null }));
    expect(bar).not.toContain("Hand-offs");
    expect(bar).toContain(HANDOFF_THREAD_NOTE);
  });

  it("labels a sent-back answer's feedback", () => {
    expect(whoText({ source: "handoff" })).toBe("Sent back by another agent");
  });
});

describe("the chain on an approval card", () => {
  const line = (chain: string[] | null | undefined) => renderToStaticMarkup(createElement(ChainLine, { approval: { chain } }));
  it("shows who asked whom when a hand-off led here", () => {
    expect(line(["Delegate", "Lead", "Writer"])).toContain("Asked by Delegate → Lead → Writer");
    // long names wrap on a compact card
    expect(line(["Delegate", "Lead"])).toContain("break-words");
  });
  it("shows nothing for one name or none", () => {
    expect(line(["Lead"])).toBe("");
    expect(line([])).toBe("");
    expect(line(null)).toBe("");
    expect(line(undefined)).toBe("");
  });
});
