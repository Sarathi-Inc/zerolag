import { describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("sonner", () => ({ toast: () => {} }));

import { SharedMemories } from "@/components/studio/memory/shared-memories";
import { SharedConnections } from "@/components/studio/connections/shared-connections";
import { SharedCardLine } from "@/components/studio/approvals/approval-card";
import {
  MEMORY_SHARE,
  SHARED_WITH_YOU,
  SHARED_MARK,
  canShareMemory,
  sharedMemoryLine,
  type MemoryRow,
} from "@/lib/memory";
import {
  APPROVER_LABEL,
  APPROVER_ME,
  LEVEL_LABELS,
  approverBody,
  callLine,
  levelOf,
  sharedConnectionLine,
  shareBody,
} from "@/lib/connections";
import { canAlwaysAllow, sharedCardLine, type Approval } from "@/lib/approvals";

const mem = (over: Partial<MemoryRow>): MemoryRow => ({ id: "m1", text: "I like tea", status: "active", shareable: true, ...over }) as MemoryRow;

describe("memory sharing copy and logic", () => {
  it("uses the exact labels", () => {
    expect(MEMORY_SHARE).toBe("Share");
    expect(SHARED_WITH_YOU).toBe("Shared with you");
  });
  it("offers Share only on facts the API says are shareable", () => {
    expect(canShareMemory(mem({}))).toBe(true);
    expect(canShareMemory(mem({ shareable: false }))).toBe(false);
    expect(canShareMemory(mem({ shareable: undefined }))).toBe(false);
  });
  it("says who shared a fact and when", () => {
    expect(sharedMemoryLine({ text: "x", shared_by: "a@b.co", shared_at: "2026-12-20T10:00:00Z" })).toBe("Shared by a@b.co on 2026-12-20");
    expect(sharedMemoryLine({ text: "x", shared_by: "a@b.co", shared_at: null })).toBe("Shared by a@b.co");
  });
  it("renders the Shared with you section read only, and nothing when empty", () => {
    const html = renderToStaticMarkup(
      <SharedMemories rows={[{ text: "Prefers tea <b>", shared_by: "a@b.co", shared_at: "2026-12-20T10:00:00Z" }]} />,
    );
    expect(html).toContain("Shared with you");
    expect(html).toContain("Prefers tea &lt;b&gt;");
    expect(html).toContain("Shared by a@b.co on 2026-12-20");
    expect(html).not.toContain("<button");
    expect(renderToStaticMarkup(<SharedMemories rows={[]} />)).toBe("");
    expect(SHARED_MARK).toBe("Shared");
  });
});

describe("connection sharing copy and logic", () => {
  it("uses the exact level and approver labels", () => {
    expect(LEVEL_LABELS).toEqual({ read: "Read only", draft: "Draft", act: "Act (each action approved)" });
    expect(APPROVER_LABEL).toBe("Who approves actions");
    expect(APPROVER_ME).toBe("Me");
  });
  it("builds the PUT body: approver only for act, and none means me", () => {
    expect(shareBody("organisation", "act", "u2")).toEqual({ audience: "organisation", level: "act", approver_id: "u2" });
    expect(shareBody("dep:d1", "act", null)).toEqual({ audience: { department_id: "d1" }, level: "act", approver_id: null });
    expect(shareBody("organisation", "read", "u2")).toEqual({ audience: "organisation", level: "read", approver_id: null });
    expect(shareBody("only_me", "act", "u2")).toEqual({ audience: "only_me", level: "act", approver_id: null });
    expect(approverBody("me")).toBeNull();
    expect(approverBody("u2")).toBe("u2");
  });
  it("reads the current level, read when not shared", () => {
    expect(levelOf({ shares: [] })).toBe("read");
    expect(levelOf({ shares: [{ level: "draft" }] })).toBe("draft");
  });
  it("describes a colleague's call without arguments", () => {
    expect(callLine({ by: "p@x.co", action: "GMAIL_SEND_EMAIL", risk: "send", outcome: "ok", at: "2026-12-21T09:30:00Z" })).toBe(
      "p@x.co: Gmail send email (send), ok, 2026-12-21",
    );
  });
  it("describes a shared connection: who, level, approver", () => {
    expect(sharedConnectionLine({ id: "s", app: "gmail", label: "Gmail", shared_by: "o@x.co", level: "act", approver: "b@x.co" })).toBe(
      "Shared by o@x.co · Act (each action approved) · Approved by b@x.co",
    );
    expect(sharedConnectionLine({ id: "s", app: "gmail", label: "Gmail", shared_by: "o@x.co", level: "read", approver: "o@x.co" })).toBe(
      "Shared by o@x.co · Read only",
    );
  });
  it("renders the Shared with you section on Connections, with no controls", () => {
    const html = renderToStaticMarkup(
      <SharedConnections rows={[{ id: "s", app: "gmail", label: "Gmail", shared_by: "o@x.co", level: "draft", approver: "o@x.co" }]} />,
    );
    expect(html).toContain("Shared with you");
    expect(html).toContain("Gmail");
    expect(html).toContain("Shared by o@x.co · Draft");
    expect(html).not.toContain("<button");
    expect(renderToStaticMarkup(<SharedConnections rows={[]} />)).toBe("");
  });
});

const card = (over: Partial<Approval>): Approval =>
  ({ id: "a", agent_id: "g", agent_name: "Delegate", summary: "", status: "pending", items: [], ...over }) as Approval;
const shared = (over = {}) => ({
  app: "gmail",
  label: "Gmail",
  owner_email: "o@x.co",
  approver_email: "o@x.co",
  requester_email: "r@x.co",
  ...over,
});

describe("approval cards on a shared connection", () => {
  it("tells the connection's owner who asked, using your app", () => {
    const a = card({ shared_connection: shared(), can_decide: true });
    expect(sharedCardLine(a)).toBe("r@x.co asked, using your Gmail.");
  });
  it("tells a named approver whose connection it is", () => {
    const a = card({ shared_connection: shared({ approver_email: "b@x.co" }), can_decide: true });
    expect(sharedCardLine(a)).toBe("r@x.co asked, using o@x.co's Gmail.");
  });
  it("tells the requester who they wait for", () => {
    const a = card({ shared_connection: shared({ approver_email: "b@x.co" }), can_decide: false });
    expect(sharedCardLine(a)).toBe("Waiting for b@x.co to approve.");
  });
  it("says nothing on an ordinary card", () => {
    expect(sharedCardLine(card({}))).toBeNull();
    expect(renderToStaticMarkup(<SharedCardLine approval={card({})} />)).toBe("");
    expect(renderToStaticMarkup(<SharedCardLine approval={card({ shared_connection: shared(), can_decide: true })} />)).toContain(
      "r@x.co asked, using your Gmail.",
    );
  });
  it("never offers always allow on a shared card", () => {
    const item = { always_allow_options: [{ choice: "default", sentence: "x" }] } as never;
    expect(canAlwaysAllow({ agent_id: "g" }, item)).toBe(true);
    expect(canAlwaysAllow({ agent_id: "g", shared_connection: shared() }, item)).toBe(false);
  });
});
