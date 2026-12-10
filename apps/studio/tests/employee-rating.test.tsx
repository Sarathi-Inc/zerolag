import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: () => {} }) }));
vi.mock("sonner", () => ({ toast: () => {} }));
vi.mock("@/components/studio/rate-run", () => ({
  RateRun: (p: { projectId: string; runId: string; from: string }) =>
    createElement("div", { "data-thumbs": p.runId, "data-from": p.from, "data-project": p.projectId }, "thumbs"),
}));

import { MessageView } from "@/components/studio/assistant/message-view";
import { EmployeeMessages, threadOrigin } from "@/components/studio/employee/employee-chat";
import { finalAnswerJob, type Job, type Msg } from "@/lib/assistant";
import { rateRun } from "@/lib/data";

const msg = (id: string, kind: Msg["kind"], body: Record<string, unknown>, job_id: string | null = null, role: Msg["role"] = "assistant"): Msg => ({
  id,
  role,
  kind,
  body,
  created_at: "2026-12-10T10:00:00Z",
  job_id,
});

const ask = msg("m1", "text", { text: "Summarise my inbox" }, null, "user");
const step = msg("m2", "progress", { step: 1, text: "Reading" }, "j1");
const answer = msg("m3", "result", { text: "Three new emails." }, "j1");
const thread = [ask, step, answer];
const done: Job = { id: "j1", status: "done" };

const view = (m: Msg, all: Msg[], rate?: { projectId: string; from: "chat" | "routine"; job: Job | null }) =>
  renderToStaticMarkup(createElement(MessageView, { msg: m, all, rate }));

afterEach(() => vi.unstubAllGlobals());

describe("thumbs under an AI employee's answer", () => {
  it("shows the thumbs under a finished job's final answer in an employee thread", () => {
    const h = view(answer, thread, { projectId: "prj_1", from: "chat", job: done });
    expect(h).toContain("Three new emails.");
    expect(h).toContain('data-thumbs="j1"');
    expect(h).toContain('data-from="chat"');
    expect(h).toContain('data-project="prj_1"');
  });

  it("never shows them in the Assistant's own chat", () => {
    const h = view(answer, thread);
    expect(h).toContain("Three new emails.");
    expect(h).not.toContain("data-thumbs");
  });

  it("hides them while the job is still running or waiting", () => {
    for (const status of ["running", "waiting"] as const) {
      expect(view(answer, thread, { projectId: "prj_1", from: "chat", job: { id: "j1", status } })).not.toContain("data-thumbs");
    }
    // an earlier job's answer stays rateable while a newer job runs
    expect(view(answer, thread, { projectId: "prj_1", from: "chat", job: { id: "j2", status: "running" } })).toContain('data-thumbs="j1"');
  });

  it("rates only a job's final answer, and nothing without a job", () => {
    const first = msg("m4", "result", { text: "Draft" }, "j1");
    const all = [ask, first, answer];
    expect(finalAnswerJob(first, all, done)).toBeNull();
    expect(finalAnswerJob(answer, all, done)).toBe("j1");
    expect(finalAnswerJob(step, all, done)).toBeNull();
    expect(finalAnswerJob(msg("m5", "result", { text: "x" }), [msg("m5", "result", { text: "x" })], null)).toBeNull();
    expect(finalAnswerJob(answer, all, { id: "j1", status: "error" })).toBeNull();
    expect(finalAnswerJob(answer, all, { id: "j1", status: "stopped" })).toBeNull();
  });

  it("a routine run's answer is rated from the routine", () => {
    expect(threadOrigin(true)).toBe("chat");
    expect(threadOrigin(false)).toBe("routine");
    const h = renderToStaticMarkup(
      createElement(EmployeeMessages, { messages: thread, rate: { projectId: "prj_1", from: threadOrigin(false), job: done } }),
    );
    expect(h).toContain('data-from="routine"');
  });

  it("posts a thumbs-down with its correction and where it came from", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ statusText: "Received" }), { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    await rateRun("prj_1", { runId: "j1", rating: "down", correction: "List the senders too.", from: "chat" });
    await rateRun("prj_1", { runId: "j2", rating: "up", from: "routine" });
    const bodies = fetchMock.mock.calls.map((c) => JSON.parse((c as unknown as [string, RequestInit])[1].body as string));
    expect(bodies).toEqual([
      { runId: "j1", rating: "down", correction: "List the senders too.", from: "chat" },
      { runId: "j2", rating: "up", from: "routine" },
    ]);
    expect((fetchMock.mock.calls[0] as unknown as [string])[0]).toBe("/api/projects/prj_1/feedback");
  });
});
