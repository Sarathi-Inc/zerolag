import { describe, expect, it, vi } from "vitest";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) =>
    createElement("a", { href, ...rest }, children),
}));
vi.mock("sonner", () => ({ toast: () => {} }));

import { OutsideAccessView, type OutsideViewProps } from "@/components/studio/employee/outside-access";
import {
  OUTSIDE_OFF_NOTE,
  REVOKE_NOTE,
  TURN_OFF_CONFIRM,
  outsideHref,
  a2aCardUrl,
  mcpSnippet,
  outsideSnippet,
  type OutsideAccess,
} from "@/lib/employees";
import {
  appName,
  canAlwaysAllow,
  isEditable,
  itemTitle,
  type ApprovalItem,
} from "@/lib/approvals";

const off: OutsideAccess = {
  enabled: false,
  slug: null,
  base_url: null,
  keys: [],
  has_webhook_secret: false,
  recent_tasks: [],
};
const on: OutsideAccess = {
  enabled: true,
  slug: "inbox-helper",
  base_url: "https://zl.example/employees/inbox-helper",
  keys: [{ id: "ekey_1", name: "Zapier", created_at: "2026-12-14T10:00:00Z", last_used_at: null }],
  has_webhook_secret: true,
  recent_tasks: [
    { id: "etk_1", status: "succeeded", thread_id: "ath_1", created_at: "2026-12-14T10:00:00Z", title: "Summarise the inbox", key_name: "Zapier" },
    { id: "etk_2", status: "queued", thread_id: null, created_at: "2026-12-14T10:01:00Z", title: "Queued one", key_name: "Billing backend" },
  ],
};
const props = (data: OutsideAccess, over: Partial<OutsideViewProps> = {}): OutsideViewProps => ({
  projectId: "prj_1",
  data,
  busy: false,
  newKey: null,
  secret: null,
  keyName: "",
  onKeyName: () => {},
  onTurnOn: () => {},
  onAskTurnOff: () => {},
  onCreateKey: () => {},
  onRevoke: () => {},
  onRotate: () => {},
  onCloseKey: () => {},
  onCloseSecret: () => {},
  ...over,
});
const html = (p: OutsideViewProps) => renderToStaticMarkup(createElement(OutsideAccessView, p));

describe("Outside access", () => {
  it("shows Turn on when outside access is off", () => {
    const out = html(props(off));
    expect(out).toContain("Turn on");
    expect(out).toContain(OUTSIDE_OFF_NOTE.replace("'", "&#x27;"));
    expect(out).not.toContain("Create key");
  });

  it("shows a new key once and never again after closing", () => {
    const shown = html(props(on, { newKey: { name: "Zapier", plaintext: "zle_secretvalue" } }));
    expect(shown).toContain("zle_secretvalue");
    expect(shown).toContain("Copy it now: it won&#x27;t be shown again.");
    const closed = html(props(on, { newKey: null }));
    expect(closed).not.toContain("zle_secretvalue");
    expect(closed).toContain("Create key");
  });

  it("lists keys and revokes one", () => {
    const out = html(props(on));
    expect(out).toContain("Zapier");
    expect(out).toContain("Never used");
    expect(out.replace(/agent-card\.json/g, "")).not.toMatch(/\bagent\b/i); // the card's file name is a protocol term
    expect(out).toContain('aria-label="Revoke Zapier"');
  });

  it("renders the curl snippet with the employee's base address", () => {
    const snippet = outsideSnippet(on.base_url!);
    expect(snippet).toContain("curl -X POST https://zl.example/employees/inbox-helper/v1/tasks");
    expect(snippet).toContain("Bearer $KEY");
    expect(html(props(on))).toContain("https://zl.example/employees/inbox-helper/v1/tasks");
  });

  it("shows the MCP client config and the A2A card address, never a real key", () => {
    const mcp = JSON.parse(mcpSnippet(on.base_url!));
    expect(mcp).toEqual({
      mcpServers: {
        "inbox-helper": {
          type: "http",
          url: "https://zl.example/employees/inbox-helper/mcp",
          headers: { Authorization: "Bearer <your key>" },
        },
      },
    });
    expect(a2aCardUrl(on.base_url!)).toBe(
      "https://zl.example/employees/inbox-helper/.well-known/agent-card.json",
    );
    const out = html(props(on));
    expect(out).toContain("Bearer &lt;your key&gt;");
    expect(out).toContain("https://zl.example/employees/inbox-helper/.well-known/agent-card.json");
    expect(out).toContain("https://zl.example/employees/inbox-helper/mcp");
  });

  it("says which key each recent task came from", () => {
    const out = html(props(on));
    expect(out).toContain("From outside · Zapier");
    expect(out).toContain("From outside · Billing backend");
  });

  it("says what revoking a key and turning access off do to waiting tasks", () => {
    expect(html(props(on))).toContain(REVOKE_NOTE);
    expect(html(props({ ...on, keys: [] }))).not.toContain(REVOKE_NOTE);
    expect(TURN_OFF_CONFIRM).toBe(
      "Every key is revoked and tasks still waiting to start are cancelled. Tasks already running carry on. Turning it on again needs new keys.",
    );
  });

  it("links recent tasks that have a thread, and not queued ones", () => {
    const out = html(props(on));
    expect(out).toContain(`href="${outsideHref("prj_1", "ath_1").replace("&", "&amp;")}"`);
    expect(out).toContain("Summarise the inbox");
    expect(out).toContain("Waiting to start");
    expect(out).not.toContain('>Queued one</a>');
  });
});

describe("Knowledge-base approval items", () => {
  const item = (over: Partial<ApprovalItem>): ApprovalItem => ({
    id: "i1",
    position: 0,
    app: "knowledge",
    action: "KNOWLEDGE_WRITE",
    risk: "write",
    label: "",
    selected: true,
    edited: false,
    status: "pending",
    error: null,
    ...over,
  });
  it("is named Knowledge base, never edited or always-allowed", () => {
    const k = item({});
    expect(appName("knowledge")).toBe("Knowledge base");
    expect(itemTitle(k)).toContain("Knowledge base");
    expect(isEditable(k)).toBe(false);
    expect(canAlwaysAllow({ agent_id: "a" }, k)).toBe(false);
    const opts = [{ choice: "default" as const, sentence: "Always allow gmail: send" }];
    expect(canAlwaysAllow({ agent_id: "a" }, { ...item({ app: "gmail", action: "send" }), always_allow_options: opts })).toBe(true);
  });
});
