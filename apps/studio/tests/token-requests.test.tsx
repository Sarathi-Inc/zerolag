import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import type React from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("sonner", () => ({ toast: () => {} }));

import { TokenRequestsView } from "@/components/studio/approvals/token-requests";
import { decideTokenRequest, listOpenTokenRequests, listTokenRequests, type TokenRequest } from "@/lib/token-requests";
import { Message } from "@/components/studio/message";

const req = (over: Partial<TokenRequest> = {}): TokenRequest => ({
  id: "r1",
  call: "approve_plan",
  agent: { id: "p1", name: "Sales helper" },
  summary: "Approve the plan",
  status: "pending",
  created_at: "2026-12-17T08:00:00Z",
  decided_at: null,
  result: null,
  error: null,
  token: "Claude Code",
  stale: false,
  changes: null,
  ...over,
});
const view = (requests: TokenRequest[]) =>
  renderToStaticMarkup(createElement(TokenRequestsView, { requests, busy: null, onDecide: () => {} }));

afterEach(() => vi.unstubAllGlobals());

describe("requests from your AI tools", () => {
  it("shows nothing without open requests", () => {
    expect(view([])).toBe("");
    expect(view([req({ status: "approved" })])).toBe("");
  });
  it("shows a pending request with Approve and Decline", () => {
    const h = view([req({ changes: ["Name", "Tools"] })]);
    expect(h).toContain("From your AI tools");
    expect(h).toContain("Claude Code");
    expect(h).toContain("Approve the plan");
    expect(h).toContain("Sales helper");
    expect(h).toContain("What changes:");
    expect(h).toContain("Tools");
    expect(h).toContain(">Approve<");
    expect(h).toContain(">Decline<");
  });
  it("shows a stale request as Out of date with only Decline", () => {
    const h = view([req({ stale: true })]);
    expect(h).toContain("Out of date");
    expect(h).toContain(">Decline<");
    expect(h).not.toContain(">Approve<");
  });
  it("shows an approving request without buttons", () => {
    const h = view([req({ status: "approving" })]);
    expect(h).toContain("Approving…");
    expect(h).not.toContain(">Decline<");
  });
});

describe("client", () => {
  it("posts the decision", async () => {
    const fn = vi.fn(async () => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fn);
    await decideTokenRequest("r1", true);
    const [path, init] = fn.mock.calls[0] as unknown as [string, RequestInit];
    expect(path).toBe("/api/token-requests/r1/decision");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ approve: true });
  });
  it("lists by status, and the open list keeps pending and approving", async () => {
    const rows = [req(), req({ id: "r2", status: "approving" }), req({ id: "r3", status: "declined" })];
    const fn = vi.fn(async () => new Response(JSON.stringify({ requests: rows }), { status: 200 }));
    vi.stubGlobal("fetch", fn);
    expect((await listTokenRequests("all")).length).toBe(3);
    expect((fn.mock.calls[0] as unknown as [string])[0]).toBe("/api/token-requests?status=all");
    expect((await listOpenTokenRequests()).map((r) => r.id)).toEqual(["r1", "r2"]);
  });
});

describe("a message from outside", () => {
  it("shows the via line as its author line", () => {
    const h = renderToStaticMarkup(createElement(Message, { role: "user", via: "From outside · Claude Code" } as React.ComponentProps<typeof Message>, "Hi"));
    expect(h).toContain("From outside · Claude Code");
    expect(h).not.toContain("From From");
  });
});
