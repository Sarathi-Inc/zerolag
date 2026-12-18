import { afterEach, describe, expect, it, vi } from "vitest";
import {
  agentSays,
  alwaysAllowBody,
  applyEdits,
  approvalIdFromResult,
  approveButton,
  canAlwaysAllow,
  decide,
  defaultChoice,
  groupByAgent,
  isExpired,
  isOpen,
  isRunning,
  itemResult,
  permissionText,
  previewRows,
  revokePermission,
  runsText,
  secondaryText,
  selectionCount,
  type Approval,
  type ApprovalItem,
} from "@/lib/approvals";

const item = (over: Partial<ApprovalItem>): ApprovalItem => ({
  id: "i1",
  position: 0,
  app: "gmail",
  action: "send_email",
  risk: "send",
  label: "Send a thank-you",
  selected: true,
  edited: false,
  status: "pending",
  error: null,
  ...over,
});
const approval = (over: Partial<Approval>): Approval => ({
  id: "a1",
  agent_id: "p1",
  agent_name: "Helper",
  summary: "Follow up",
  status: "pending",
  edited: false,
  item_count: 1,
  risk_counts: {},
  created_at: null,
  expires_at: null,
  decided_at: null,
  items: [],
  ...over,
});

afterEach(() => vi.unstubAllGlobals());

describe("preview formatting", () => {
  it("shows email as To, Subject, Body", () => {
    const rows = previewRows({ to: "a@b.co", subject: "Hi", body: "Hello", cc: "x" });
    expect(rows.map((r) => [r.label, r.value])).toEqual([
      ["To", "a@b.co"],
      ["Subject", "Hi"],
      ["Body", "Hello"],
      ["Cc", "x"],
    ]);
  });
  it("shows custom HTTP as method and path", () => {
    const rows = previewRows({ method: "POST", path: "/v1/things", body: { a: 1 } });
    expect(rows.map((r) => [r.label, r.value])).toEqual([
      ["Method", "POST"],
      ["Path", "/v1/things"],
      ["Body", '{"a":1}'],
    ]);
  });
  it("falls back to key and value rows, editable only for strings", () => {
    const rows = previewRows({ title: "Lunch", count: 3, tags: ["a", "b"] });
    expect(rows.map((r) => [r.label, r.value, r.editable])).toEqual([
      ["Title", "Lunch", true],
      ["Count", "3", false],
      ["Tags", "a, b", false],
    ]);
    expect(previewRows(null)).toEqual([]);
  });
  it("applies edits to string fields only", () => {
    expect(applyEdits({ subject: "Hi", n: 1 }, { subject: "Hello", n: "9" })).toEqual({ subject: "Hello", n: 1 });
  });
});

describe("selection and approve button", () => {
  it("counts the selected items", () => {
    expect(selectionCount({ a: true, b: false, c: true })).toBe(2);
    expect(approveButton([item({})], { i1: true }, false).label).toBe("Approve (1)");
  });
  it("makes a payment confirm on the second click", () => {
    const items = [item({ id: "p", risk: "pay" })];
    expect(approveButton(items, { p: true }, false)).toEqual({ label: "Approve (1)", step: "approve" });
    expect(approveButton(items, { p: true }, true)).toEqual({ label: "Confirm payment", step: "confirm" });
    // an unselected payment needs no confirmation
    expect(approveButton(items, { p: false }, true).step).toBe("approve");
  });
  it("offers always-allow only when the API gives rule options for an agent", () => {
    const opts = [{ choice: "default" as const, sentence: "Always allow inserts into leads" }];
    expect(canAlwaysAllow({ agent_id: "p1" }, { always_allow_options: opts })).toBe(true);
    expect(canAlwaysAllow({ agent_id: "p1" }, { always_allow_options: [] })).toBe(false);
    expect(canAlwaysAllow({ agent_id: "p1" }, {})).toBe(false);
    expect(canAlwaysAllow({ agent_id: null }, { always_allow_options: opts })).toBe(false);
  });
  it("preselects the exact recipients and sends each ticked item's choice", () => {
    const two = [
      { choice: "exact" as const, sentence: "Always allow emails to a@acme.com" },
      { choice: "domain" as const, sentence: "Always allow emails to anyone at acme.com" },
    ];
    expect(defaultChoice(two)).toBe("exact");
    expect(defaultChoice([{ choice: "default", sentence: "x" }])).toBe("default");
    expect(alwaysAllowBody(["i1", "i2", "i3"], { i1: true, i3: true }, { i1: "domain" })).toEqual([
      { item_id: "i1", choice: "domain" },
      { item_id: "i3", choice: "default" },
    ]);
  });
  it("shows rules as their sentences, with how often they ran", () => {
    const p = { id: "spr_1", app: "gmail", action: "GMAIL_SEND_EMAIL", created_at: null };
    expect(permissionText({ ...p, sentence: "Emails to anyone at acme.com" })).toBe(
      "Emails to anyone at acme.com",
    );
    expect(runsText(0)).toBe("");
    expect(runsText(1)).toBe("Ran once this week");
    expect(runsText(4)).toBe("Ran 4 times this week");
  });
});

describe("states", () => {
  it("treats an expired approval as read-only", () => {
    expect(isExpired(approval({ status: "expired" }))).toBe(true);
    expect(isOpen(approval({ status: "expired" }))).toBe(false);
    expect(isOpen(approval({}))).toBe(true);
  });
  it("is running while selected items wait to run", () => {
    expect(isRunning(approval({ status: "approved", items: [item({ status: "running" })] }))).toBe(true);
    expect(isRunning(approval({ status: "approved", items: [item({ status: "ok" })] }))).toBe(false);
  });
  it("reports per-item results in plain sentences", () => {
    expect(itemResult(item({ status: "ok" }))).toEqual({ ok: true, text: "Done." });
    expect(itemResult(item({ status: "error", error: "The app said no." }))).toEqual({ ok: false, text: "The app said no." });
    expect(itemResult(item({ status: "pending" }))).toBeNull();
  });
});

describe("agent-written text", () => {
  it("is always attributed to the agent", () => {
    expect(agentSays("Safe, routine")).toBe("The agent says: Safe, routine");
    expect(secondaryText(approval({ summary: "Follow up" }), item({ label: "Harmless" }))).toEqual([
      "The agent says: Follow up",
      "The agent says: Harmless",
    ]);
  });
});

describe("approval_required results", () => {
  it("finds the approval in a result object or its JSON", () => {
    const r = { ok: false, status: "approval_required", approval_id: "apr_1", message: "Waiting" };
    expect(approvalIdFromResult(r)).toBe("apr_1");
    expect(approvalIdFromResult(JSON.stringify({ result: r }))).toBe("apr_1");
    expect(approvalIdFromResult("plain text")).toBeNull();
    expect(approvalIdFromResult({ ok: true })).toBeNull();
  });
});

describe("client", () => {
  it("posts decisions and revokes permissions", async () => {
    const fn = vi.fn(async () => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fn);
    await decide("a1", { approve: true, selected: ["i1"], always_allow: ["i1"] });
    const [path, init] = fn.mock.calls[0] as unknown as [string, RequestInit];
    expect(path).toBe("/api/approvals/a1/decision");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ approve: true, selected: ["i1"], always_allow: ["i1"] });
    vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 204 })));
    const del = vi.fn(async () => new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", del);
    await revokePermission("p1", "spr_1");
    expect((del.mock.calls[0] as unknown as [string])[0]).toBe("/api/agents/p1/permissions/spr_1");
  });
});

describe("groupByAgent", () => {
  const perm = (agent_id: string, agent_name: string | null, action: string) => ({
    id: `spr_${action}`,
    agent_id,
    agent_name,
    app: "gmail",
    action,
    created_at: null,
  });
  it("groups the permissions by agent, keeping the API's order", () => {
    const groups = groupByAgent([
      perm("prj_a", "Delegate", "send_email"),
      perm("prj_a", "Delegate", "create_draft"),
      perm("prj_b", "Support", "send_email"),
    ]);
    expect(groups.map((g) => [g.agent_id, g.agent_name, g.permissions.map((p) => p.action)])).toEqual([
      ["prj_a", "Delegate", ["send_email", "create_draft"]],
      ["prj_b", "Support", ["send_email"]],
    ]);
  });
  it("names an untitled agent", () => {
    expect(groupByAgent([perm("prj_c", null, "x")])[0].agent_name).toBe("Untitled agent");
    expect(groupByAgent([])).toEqual([]);
  });
});

describe("an approval's hand-off chain", () => {
  it("joins two or more names with arrows", async () => {
    const { chainLine } = await import("@/lib/approvals");
    expect(chainLine(["Delegate", "Lead"])).toBe("Asked by Delegate → Lead");
    expect(chainLine(["A", "B", "C"])).toBe("Asked by A → B → C");
  });
  it("is nothing without a chain of two", async () => {
    const { chainLine } = await import("@/lib/approvals");
    expect(chainLine(["Lead"])).toBeNull();
    expect(chainLine([])).toBeNull();
    expect(chainLine(null)).toBeNull();
    expect(chainLine(undefined)).toBeNull();
  });
});
