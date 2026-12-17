import { describe, expect, it, vi } from "vitest";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import type { Job, Msg } from "@/lib/assistant";
import type { HandoffTrace } from "@/lib/data";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => createElement("a", { href, ...rest }, children),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: () => {} }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("sonner", () => ({ toast: () => {} }));
// The loader fetches in an effect, which a static render never runs: stand in for it with a marker
// naming the job it was mounted for. The view (the real guard) is kept.
vi.mock("@/components/studio/handoff-trace", async (actual) => ({
  ...(await actual<typeof import("@/components/studio/handoff-trace")>()),
  HandoffTrace: ({ jobId, running }: { jobId: string; running?: boolean }) =>
    createElement("div", { "data-trace": jobId, "data-running": running ? "yes" : "no" }),
}));

import { HandoffTraceView, traceSpots } from "@/components/studio/handoff-trace";
import { DelegateTaskView } from "@/components/studio/delegate/delegate-task";
import { EmployeeMessages } from "@/components/studio/employee/employee-chat";

const msg = (id: string, job: string | null, kind: Msg["kind"] = "text", role: Msg["role"] = "assistant", text = id): Msg => ({
  id,
  role,
  kind,
  body: { text },
  created_at: "2026-12-17T10:00:00Z",
  job_id: job,
});

const delegate = (messages: Msg[], job: Job) =>
  renderToStaticMarkup(
    createElement(DelegateTaskView, {
      messages,
      job,
      isPrivate: false,
      totals: { spent: 0.1, seconds: 60 },
      elapsed: 60,
      steps: {},
      onSend: () => {},
      onStop: () => {},
      onNew: () => {},
    }),
  );

const marks = (out: string) => [...out.matchAll(/data-trace="([^"]+)" data-running="(yes|no)"/g)].map((m) => [m[1], m[2]]);

describe("where a task's hand-offs show", () => {
  it("places each job's trace after its last message; a job with none shown goes last", () => {
    const spots = traceSpots([msg("a", "j1"), msg("b", "j1"), msg("c", null), msg("d", "j2")], ["j1", "j2", "j3"]);
    expect(Object.fromEntries(spots.after)).toEqual({ b: ["j1"], d: ["j2"] });
    expect(spots.trailing).toEqual(["j3"]);
  });

  it("Delegate: a job that stopped after handing off still shows its hand-offs", () => {
    const out = delegate([msg("u", "j1", "text", "user", "Summarise"), msg("p", "j1", "progress")], { id: "j1", status: "stopped" });
    expect(out).toContain("Stopped. Nothing else was sent.");
    expect(marks(out)).toEqual([["j1", "no"]]);
  });

  it("Delegate: one trace per job, however each ended; the running one is told it runs", () => {
    const out = delegate(
      [
        msg("u1", "j1", "text", "user", "Summarise"),
        msg("q1", "j1", "question", "assistant", "Which file?"),
        msg("u2", "j2", "text", "user", "This one"),
        msg("r2", "j2", "result", "assistant", "Done"),
        msg("u3", "j3", "text", "user", "Shorter"),
      ],
      { id: "j3", status: "running" },
    );
    expect(marks(out)).toEqual([
      ["j1", "no"],
      ["j2", "no"],
      ["j3", "yes"],
    ]);
  });

  it("Delegate without hand-offs shows no Hand-offs section: the trace's view renders nothing for none", () => {
    const out = delegate([msg("u", "j1", "text", "user", "Summarise"), msg("r", "j1", "result", "assistant", "Here it is")], {
      id: "j1",
      status: "done",
    });
    expect(marks(out)).toEqual([["j1", "no"]]);
    const none: HandoffTrace = { root: { job_id: "j1", agent: "Delegate", status: "done", spent_usd: "0.1" }, handoffs: [] };
    expect(renderToStaticMarkup(createElement(HandoffTraceView, { trace: none }))).toBe("");
  });

  it("an employee's chat, routine or outside thread shows each job's hand-offs", () => {
    const messages = [msg("u1", "j1", "text", "user"), msg("r1", "j1", "result"), msg("u2", "j2", "text", "user")];
    const out = renderToStaticMarkup(createElement(EmployeeMessages, { messages, traces: { job: { id: "j2", status: "running" } } }));
    expect(marks(out)).toEqual([
      ["j1", "no"],
      ["j2", "yes"],
    ]);
    expect(out.indexOf('data-trace="j1"')).toBeGreaterThan(out.indexOf('data-msg="r1"'));
  });

  it("a thread opened without traces (a hand-off's or a collaborator's) shows none", () => {
    const out = renderToStaticMarkup(createElement(EmployeeMessages, { messages: [msg("r1", "j1", "result")] }));
    expect(marks(out)).toEqual([]);
  });
});
