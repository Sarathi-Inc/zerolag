import { describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: () => {} }) }));
vi.mock("sonner", () => ({ toast: () => {} }));
vi.mock("@/components/studio/approvals/approval-card", () => ({
  ApprovalCard: ({ id }: { id: string }) => createElement("div", { "data-approval": id }, "approval card"),
}));
vi.mock("@/components/studio/browser/run-detail", () => ({
  RunDetail: ({ id }: { id: string }) => createElement("div", { "data-run": id }, "browser run"),
}));

vi.mock("@/components/studio/approvals/permissions", () => ({
  Permissions: ({ agentId }: { agentId: string }) => createElement("section", { "data-agent": agentId }, "Always allowed"),
}));

import { MessageView, EmployeeCardView, PlanCard } from "@/components/studio/assistant/message-view";
import { AssistantPermissionsView } from "@/components/studio/assistant/permissions";
import { AssistantComposerView } from "@/components/studio/assistant/composer-view";
import { EmptyState } from "@/components/studio/assistant/chat";
import { composerLocked, currentStep, employeeButton, getIdentity, mergeMessages, type Msg } from "@/lib/assistant";

const msg = (id: string, kind: Msg["kind"], body: Record<string, unknown>, role: Msg["role"] = "assistant"): Msg => ({
  id,
  role,
  kind,
  body,
  created_at: "2026-12-05T10:00:00Z",
});
const html = (m: Msg, all: Msg[] = [m]) => renderToStaticMarkup(createElement(MessageView, { msg: m, all }));

describe("message rendering", () => {
  it("renders each kind", () => {
    expect(html(msg("1", "text", { text: "hello" }, "user"))).toContain("hello");
    expect(html(msg("2", "progress", { step: 1, text: "Reading email" }))).toContain("Reading email");
    expect(html(msg("3", "result", { text: "Alice, Bob, Cy" }))).toContain("Alice, Bob, Cy");
    expect(html(msg("4", "error", { text: "That failed" }))).toContain("That failed");
    expect(html(msg("5", "approval", { approval_id: "ap1" }))).toContain("approval card");
    const b = html(msg("6", "browser", { run_id: "r1" }));
    expect(b).toContain("browser run");
    expect(html(msg("7", "plan", { steps: ["Read", "Count"] }))).toContain("Count");
  });
  it("employee card title and details", () => {
    const out = html(msg("8", "employee", { name: "Inbox summariser", why: "Runs weekly", request: "x" }));
    expect(out).toContain("Create an AI employee for this");
    expect(out).toContain("Inbox summariser");
    expect(out).not.toContain("msg-");
  });
});

describe("plan highlight", () => {
  const plan = msg("p", "plan", { steps: ["One", "Two", "Three"] });
  it("follows the latest progress", () => {
    const all = [plan, msg("a", "progress", { step: 1, text: "a" }), msg("b", "progress", { step: 2, text: "b" })];
    expect(currentStep(all, plan)).toBe(2);
    const out = renderToStaticMarkup(createElement(PlanCard, { steps: ["One", "Two", "Three"], current: 2 }));
    expect(out.match(/data-current="true"/g)).toHaveLength(1);
    expect(out).toMatch(/data-current="true"[^>]*>.*?Two/);
  });
  it("highlights nothing before progress", () => {
    expect(currentStep([plan], plan)).toBe(0);
  });
});

describe("composer lock", () => {
  const view = (locked: boolean) =>
    renderToStaticMarkup(createElement(AssistantComposerView, { locked, onSend: () => {}, onStop: () => {} }));
  it("is disabled with Stop while a job is active", () => {
    expect(composerLocked({ id: "j", status: "running" })).toBe(true);
    expect(composerLocked({ id: "j", status: "waiting" })).toBe(true);
    expect(composerLocked({ id: "j", status: "done" })).toBe(false);
    expect(composerLocked(null)).toBe(false);
    const out = view(true);
    expect(out).toContain("disabled");
    expect(out).toContain("Stop");
  });
  it("is open with no Stop otherwise", () => {
    const out = view(false);
    expect(out).not.toContain("Stop");
    expect(out).toContain('aria-label="Send"');
  });
});

describe("employee card", () => {
  const body = { name: "N", why: "W", request: "R" };
  const view = (b: typeof body & { project_id?: string }, creating: boolean) =>
    renderToStaticMarkup(createElement(EmployeeCardView, { body: b, creating, onCreate: () => {}, onDismiss: () => {} }));
  it("disables Create after the first click", () => {
    expect(employeeButton(body, false)).toEqual({ label: "Create", disabled: false });
    expect(employeeButton(body, true).disabled).toBe(true);
    expect(view(body, true)).toMatch(/<button[^>]*disabled[^>]*>Creating/);
  });
  it("shows the request as plain text, attributed to the Assistant", () => {
    const out = view({ ...body, request: "Every Monday <b>email</b> me a summary" }, false);
    expect(out).toContain("The Assistant suggests:");
    expect(out).toContain("Every Monday &lt;b&gt;email&lt;/b&gt; me a summary");
    expect(out).not.toContain("<b>");
  });
  it("shows Open once a project exists", () => {
    const out = view({ ...body, project_id: "p1" }, false);
    expect(out).toContain("Open");
    expect(out).not.toContain("Not now");
    expect(out).not.toContain("p1");
  });
});

describe("misc", () => {
  it("empty state has three examples", () => {
    const out = renderToStaticMarkup(createElement(EmptyState, { onPick: () => {} }));
    expect(out).toContain("Ask me to do something — I can use your apps, the web and a browser.");
    expect(out.match(/<button/g)).toHaveLength(3);
  });
  it("merges messages by id", () => {
    const a = msg("1", "text", { text: "a" });
    expect(mergeMessages([a], [a, msg("2", "text", { text: "b" })])).toHaveLength(2);
  });
});

describe("the Assistant's standing permissions", () => {
  it("reads the identity from the session-only endpoint", async () => {
    const fn = vi.fn(async () => new Response(JSON.stringify({ agent_id: "prj_a" }), { status: 200 }));
    vi.stubGlobal("fetch", fn);
    expect(await getIdentity()).toBe("prj_a");
    expect((fn.mock.calls[0] as unknown as [string])[0]).toBe("/api/assistant/identity");
    vi.unstubAllGlobals();
  });
  it("shows the Always allowed list for the Assistant's agent, nothing before it exists", () => {
    const out = renderToStaticMarkup(createElement(AssistantPermissionsView, { agentId: "prj_a" }));
    expect(out).toContain("Always allowed");
    expect(out).toContain('data-agent="prj_a"');
    expect(renderToStaticMarkup(createElement(AssistantPermissionsView, { agentId: null }))).toBe("");
  });
});
