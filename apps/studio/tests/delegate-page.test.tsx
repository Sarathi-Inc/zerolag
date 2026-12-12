import { describe, expect, it, vi } from "vitest";
import { createElement, isValidElement, type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: () => {} }) }));
vi.mock("sonner", () => ({ toast: () => {} }));
vi.mock("@/components/studio/approvals/approval-card", () => ({
  ApprovalCard: ({ id }: { id: string }) => createElement("div", { "data-approval": id }, "approval card"),
}));
vi.mock("@/components/studio/browser/run-detail", () => ({
  RunDetail: ({ id }: { id: string }) => createElement("div", { "data-run": id }, "browser run"),
}));

import { DelegateReadyView, ExampleCards, READY_EXAMPLES } from "@/components/studio/delegate/delegate-ready";
import { DelegateTaskView, type TaskViewProps } from "@/components/studio/delegate/delegate-task";
import { RunningPill, type Pill } from "@/components/studio/delegate/running-pill";
import { TaskResult } from "@/components/studio/delegate/task-result";
import { FORGET_LABEL, ForgetTaught, ForgetTaughtView } from "@/components/studio/delegate/forget-taught";
import { TaskRail } from "@/components/studio/delegate/task-rail";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import type { Job, Msg } from "@/lib/assistant";

const msg = (id: string, kind: Msg["kind"], body: Record<string, unknown>, role: Msg["role"] = "assistant"): Msg => ({
  id,
  role,
  kind,
  body,
  created_at: "2026-12-12T10:00:00Z",
  job_id: role === "user" ? null : "j1",
});

/** Every element in a rendered tree (function components without hooks are called). */
function walk(node: ReactNode, out: ReactElement[] = []): ReactElement[] {
  if (Array.isArray(node)) {
    node.forEach((n) => walk(n, out));
    return out;
  }
  if (!isValidElement(node)) return out;
  out.push(node);
  walk((node.props as { children?: ReactNode }).children, out);
  return out;
}

const readyProps = {
  text: "",
  onText: () => {},
  onSend: () => {},
  isPrivate: false,
  onPrivate: () => {},
  memories: 14 as number | null,
  pills: [] as Pill[],
  busy: false,
};
const ready = (over: Partial<typeof readyProps> = {}) =>
  renderToStaticMarkup(createElement(DelegateReadyView, { ...readyProps, ...over }));

describe("ready", () => {
  it("shows the headline, the box, the private switch and the History line", () => {
    const out = ready();
    expect(out).toContain("Hand it over. <em>Consider it done.</em>");
    expect(out).toContain("Describe the result you want. Zerolag plans the work");
    expect(out).toContain('aria-label="Describe the result you want"');
    expect(out).toContain("Private: nothing from this task is remembered");
    expect(out).not.toContain("No chat history.");
    expect(out).toContain("Every task is kept in");
    expect(out).toContain("Each new task starts clean; what it learns about you stays in Memory.");
    expect(out).toContain("What happens when you hand something over");
  });
  it("points at Connections and Memory, and hides Memory when it's off", () => {
    expect(ready()).toContain("Remembers 14 things about you");
    expect(ready()).toContain('href="/connections"');
    expect(ready()).toContain('href="/delegate/history"');
    const off = ready({ memories: null });
    expect(off).not.toContain("Remembers");
    expect(off).not.toContain('href="/memory"');
  });
  it("has four examples, and clicking one fills the box", () => {
    expect(READY_EXAMPLES).toHaveLength(4);
    const out = ready();
    for (const e of READY_EXAMPLES) expect(out).toContain(e.text.replace(/'/g, "&#x27;"));
    const onPick = vi.fn();
    const buttons = walk(ExampleCards({ onPick })).filter((e) => e.type === "button");
    expect(buttons).toHaveLength(4);
    (buttons[2].props as { onClick: () => void }).onClick();
    expect(onPick).toHaveBeenCalledWith(READY_EXAMPLES[2].text);
    expect(ready({ text: READY_EXAMPLES[2].text })).toContain(`>${READY_EXAMPLES[2].text.replace(/'/g, "&#x27;")}</textarea>`);
  });
  it("shows the running pill above the box", () => {
    const out = ready({ pills: [{ id: "t1", title: "Weekly report", state: "working" }] });
    expect(out.indexOf("Still working on")).toBeLessThan(out.indexOf("Describe the result you want"));
    expect(out).not.toContain("Tasks in progress");
  });
  it("lists every active task, one pill each, when more than one runs", () => {
    const out = ready({
      pills: [
        { id: "t2", title: "Send the invoices", state: "waiting" },
        { id: "t1", title: "Weekly report", state: "working" },
      ],
    });
    expect(out).toContain('aria-label="Tasks in progress"');
    expect(out).toContain('href="/delegate/t2"');
    expect(out).toContain('href="/delegate/t1"');
    expect(out.indexOf("Waiting for your OK on")).toBeLessThan(out.indexOf("Still working on"));
  });
});

describe("running pill", () => {
  const pill = (state: "working" | "waiting" | "asking" | "done") =>
    renderToStaticMarkup(createElement(RunningPill, { pill: { id: "t1", title: "Weekly report", state } }));
  it("says what the task is doing and links to it", () => {
    expect(pill("working")).toContain("Still working on");
    expect(pill("waiting")).toContain("Waiting for your OK on");
    expect(pill("done")).toContain("Finished:");
    expect(pill("asking")).toMatch(/Has a question:<\/span><b[^>]*>Weekly report<\/b>/);
    for (const s of ["working", "waiting", "asking", "done"] as const) {
      expect(pill(s)).toContain("Weekly report");
      expect(pill(s)).toContain('href="/delegate/t1"');
    }
  });
});

const first = msg("u1", "text", { text: "Compare three pricing pages" }, "user");
const plan = msg("p", "plan", { steps: ["Find the pages", "Read them", "Write the table"] });
const result = msg("r", "result", {
  text: "Cheapest is B [1], dearest is C [2].",
  sources: [
    { n: 1, title: "B pricing", url: "https://b.example/pricing" },
    { n: 2, title: "C pricing", url: null },
  ],
});
const job = (status: Job["status"]): Job => ({ id: "j1", status });
const taskProps = (over: Partial<TaskViewProps> = {}): TaskViewProps => ({
  messages: [first, plan, result],
  job: job("done"),
  isPrivate: false,
  totals: { spent: 0.12, seconds: 95 },
  steps: {},
  elapsed: 95,
  onSend: () => {},
  onStop: () => {},
  onNew: () => {},
  ...over,
});
const task = (over: Partial<TaskViewProps> = {}) => renderToStaticMarkup(createElement(DelegateTaskView, taskProps(over)));

describe("task", () => {
  it("shows the first message as the title and the status", () => {
    const out = task();
    expect(out).toContain("Compare three pricing pages</h1>");
    expect(out).toContain("Delegate · done");
    expect(task({ job: job("running") })).toContain("Delegate · working");
    expect(task({ job: job("waiting") })).toContain("Delegate · waiting for you");
    expect(task({ job: job("stopped") })).toContain("Delegate · stopped");
  });
  it("composer is locked while a job runs", () => {
    const running = task({ job: job("running") });
    expect(running).toMatch(/<textarea[^>]* disabled=""/);
    expect(running).toContain("Stop");
    expect(running).not.toContain("New task");
    const done = task();
    expect(done).not.toMatch(/<textarea[^>]* disabled=""/);
    expect(done).toContain("Ask for a change, or answer its question…");
    expect(done).toContain("New task");
  });
  it("links to History next to New task and Stop", () => {
    expect(task()).toContain('href="/delegate/history"');
    expect(task({ job: job("running") })).toContain('href="/delegate/history"');
  });
  it("receipt only for a finished job", () => {
    expect(task()).toContain("Finished in 1 min 35 s");
    for (const s of ["running", "waiting", "stopped", "error"] as const) expect(task({ job: job(s) })).not.toContain("Finished in");
  });
  it("says so when it stopped or failed", () => {
    expect(task({ job: job("stopped") })).toContain("Stopped. Nothing else was sent.");
    expect(task({ job: { id: "j1", status: "error", error: "The daily limit was reached." } })).toContain(
      "The daily limit was reached.",
    );
  });
  it("wraps an OK in a Needs your OK card", () => {
    const out = task({ messages: [first, plan, msg("a", "approval", { approval_id: "ap1" })], job: job("waiting") });
    expect(out).toContain("Needs your OK");
    expect(out).toContain('data-approval="ap1"');
  });
  it("ticks the plan", () => {
    const out = task({ messages: [first, plan, msg("g", "progress", { step: 2, text: "Reading" })], job: job("running") });
    expect(out.match(/data-state="done"/g)).toHaveLength(1);
    expect(out.match(/data-state="now"/g)).toHaveLength(1);
    expect(out.match(/data-state="todo"/g)).toHaveLength(1);
  });
  it("offers the employee card as Make it an AI employee", () => {
    const out = task({ messages: [first, msg("e", "employee", { name: "Pricing watcher", why: "w", request: "r" })] });
    expect(out).toContain("Make it an AI employee");
  });
  it("private task hides memory actions", () => {
    const open = task();
    expect(open).toContain("Correct this");
    expect(open).toContain('href="/memory"');
    const priv = task({ isPrivate: true });
    expect(priv).not.toContain("Correct this");
    expect(priv).not.toContain('href="/memory"');
  });
  it("lists what it used", () => {
    const out = task({
      steps: { j1: [{ seq: 1, tool: "web_search", summary: "Searched the web for “pricing”", status: "ok", at: "2026-12-12T10:00:01Z" }] },
    });
    expect(out).toContain("What it used");
    expect(out).toContain("The web");
    expect(out).toContain("Searched the web for “pricing”");
  });
});

describe("forget what this task taught", () => {
  const rail = (isPrivate: boolean) =>
    walk(TaskRail({ status: "done", seconds: 1, spent: 0, used: [], isPrivate, threadId: "t1" }));
  it("shows on a non-private task, not on a private one", () => {
    const open = rail(false).find((e) => e.type === ForgetTaught);
    expect((open?.props as { threadId: string }).threadId).toBe("t1");
    expect(rail(true).some((e) => e.type === ForgetTaught)).toBe(false);
    expect(task({ isPrivate: true, threadId: "t1" })).not.toContain(FORGET_LABEL);
    expect(task({ threadId: "t1" })).toContain(FORGET_LABEL);
  });
  it("asks before deleting", () => {
    const onOpenChange = vi.fn();
    const tree = walk(ForgetTaughtView({ open: false, onOpenChange, onConfirm: async () => {} }));
    const button = tree.find((e) => (e.props as { children?: unknown }).children === FORGET_LABEL);
    (button?.props as { onClick: () => void }).onClick();
    expect(onOpenChange).toHaveBeenCalledWith(true);
    const confirm = tree.find((e) => e.type === ConfirmDialog);
    expect((confirm?.props as { title: string; destructive: boolean }).title).toBe(FORGET_LABEL);
    expect((confirm?.props as { destructive: boolean }).destructive).toBe(true);
  });
});

describe("result", () => {
  it("renders numbered chips and links only for sources with a url", () => {
    const out = renderToStaticMarkup(createElement(TaskResult, { msg: result, isPrivate: false }));
    expect(out).toContain('href="#src-r-1"');
    expect(out).toContain('href="#src-r-2"');
    expect(out).toContain('id="src-r-1"');
    expect(out).toContain('href="https://b.example/pricing"');
    expect(out).toContain("C pricing");
    expect(out.match(/href="https?:/g)).toHaveLength(1);
    expect(out).toContain("Copy");
  });
});

describe("a task that asks a question", () => {
  const question = msg("q", "question", { text: "Which city?" });
  const asking = () => task({ messages: [first, plan, question], job: job("done") });
  it("shows the question as a card to answer below", () => {
    const out = asking();
    expect(out).toContain('aria-label="Delegate asks"');
    expect(out).toContain(">Delegate asks</p>");
    expect(out).toContain("Which city?");
    expect(out).toContain("Answer below, and it carries on.");
  });
  it("says it needs an answer, with no receipt", () => {
    const out = asking();
    expect(out).toContain("Delegate · needs your answer");
    expect(out).not.toContain("Delegate · done");
    expect(out).not.toContain("Finished in");
    expect(out).toContain("Needs your answer");
  });
  it("asks for the answer in the box", () => {
    const out = asking();
    expect(out).not.toMatch(/<textarea[^>]* disabled=""/);
    expect(out).toContain('placeholder="Answer its question…"');
    expect(task()).not.toContain('placeholder="Answer its question…"');
  });
  it("the rail chip reads Needs your answer", () => {
    const out = renderToStaticMarkup(
      createElement(TaskRail, { status: "asking", seconds: 3, spent: 0, used: [], isPrivate: false }),
    );
    expect(out).toContain("Needs your answer");
  });
});
