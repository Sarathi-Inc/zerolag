import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import type React from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("sonner", () => ({ toast: () => {} }));

import { TokenRequestsView } from "@/components/studio/approvals/token-requests";
import { createPoller, decideTokenRequest, listOpenTokenRequests, listTokenRequests, pollDelay, type TokenRequest } from "@/lib/token-requests";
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
  renderToStaticMarkup(createElement(TokenRequestsView, { requests, busy: new Set<string>(), onDecide: () => {} }));

const view2 = (requests: TokenRequest[], busy: ReadonlySet<string>) =>
  renderToStaticMarkup(createElement(TokenRequestsView, { requests, busy, onDecide: () => {} }));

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
  it("shows a use-token request's terms, its name quoted as the AI tool's words", () => {
    const h = view([
      req({
        call: "request_use_token",
        summary: "A token for Billing backend to use and approve for Sales helper",
        use_token: { name: "Billing <b>backend</b>", daily_cap_usd: "2.00", expires_in_days: 30, approve: true },
      }),
    ]);
    expect(h).toContain("“Billing &lt;b&gt;backend&lt;/b&gt;”");
    expect(h).toContain("(from the AI tool)");
    expect(h).toContain("$2.00 a day");
    expect(h).toContain("in 30 days");
    expect(h).toContain("Can answer its tasks&#x27; approvals");
    expect(h).toContain(">Approve<");
    const plain = view([
      req({ call: "request_use_token", use_token: { name: "Reports", daily_cap_usd: "5.00", expires_in_days: 90, approve: false } }),
    ]);
    expect(plain).toContain("Can&#x27;t answer approvals");
    expect(view([req()])).not.toContain("Daily cap");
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
  it("lists by status, and the open list asks for status=open", async () => {
    const fn = vi.fn(async () => new Response(JSON.stringify({ requests: [req()] }), { status: 200 }));
    vi.stubGlobal("fetch", fn);
    expect((await listTokenRequests("all")).length).toBe(1);
    expect((fn.mock.calls[0] as unknown as [string])[0]).toBe("/api/token-requests?status=all");
    await listOpenTokenRequests();
    expect((fn.mock.calls[1] as unknown as [string])[0]).toBe("/api/token-requests?status=open");
  });
  it("a card busy on its own: deciding B leaves A's busy state alone", () => {
    const busy = new Set(["r2"]);
    const h = view2([req(), req({ id: "r2" })], busy);
    // only r2's two buttons are disabled
    expect(h.match(/disabled=""/g)?.length).toBe(2);
  });
});

describe("a message from outside", () => {
  it("shows the via line as its author line", () => {
    const h = renderToStaticMarkup(createElement(Message, { role: "user", via: "From outside · Claude Code" } as React.ComponentProps<typeof Message>, "Hi"));
    expect(h).toContain("From outside · Claude Code");
    expect(h).not.toContain("From From");
  });
});

describe("poll cadence", () => {
  const rig = (over: { hidden?: () => boolean; load?: () => Promise<TokenRequest[]> } = {}) => {
    const timers: { fn: () => void; ms: number }[] = [];
    const lists: TokenRequest[][] = [];
    const load = vi.fn(over.load ?? (async () => [req()]));
    const p = createPoller({
      load,
      onList: (l) => lists.push(l),
      isHidden: over.hidden ?? (() => false),
      schedule: (fn, ms) => {
        timers.push({ fn, ms });
        return timers.length;
      },
      cancel: () => {},
    });
    return { p, timers, lists, load };
  };
  const settle = () => new Promise((r) => setTimeout(r, 0));

  it("is 3 s while something is open and 30 s when nothing is", () => {
    expect(pollDelay(2)).toBe(3000);
    expect(pollDelay(0)).toBe(30_000);
  });
  it("schedules the next ask only after the last finished, backing off when empty", async () => {
    let n = 0;
    const { p, timers } = rig({ load: async () => (n++ === 0 ? [req()] : []) });
    p.start();
    await settle();
    expect(timers.map((t) => t.ms)).toEqual([3000]);
    timers[0].fn();
    await settle();
    expect(timers.map((t) => t.ms)).toEqual([3000, 30_000]);
  });
  it("a hidden page doesn't ask", async () => {
    const { p, load, timers } = rig({ hidden: () => true });
    p.start();
    await settle();
    expect(load).not.toHaveBeenCalled();
    expect(timers.length).toBe(1);
  });
  it("drops an answer that started before a decision finished", async () => {
    let release: (l: TokenRequest[]) => void = () => {};
    const { p, lists } = rig({ load: () => new Promise((r) => (release = r)) });
    p.start();
    p.bump();
    release([req()]);
    await settle();
    expect(lists).toEqual([]);
  });
  it("a wake while an ask is on its way asks once more after it, in one chain", async () => {
    const releases: ((l: TokenRequest[]) => void)[] = [];
    const { p, timers, load } = rig({ load: () => new Promise((r) => releases.push(r)) });
    p.start();
    expect(load).toHaveBeenCalledTimes(1);
    p.wake();
    p.wake();
    expect(load).toHaveBeenCalledTimes(1); // nothing alongside the ask on its way
    releases[0]([req()]);
    await settle();
    expect(load).toHaveBeenCalledTimes(2); // the wake, right after
    expect(timers).toEqual([]);
    releases[1]([]);
    await settle();
    expect(timers.map((t) => t.ms)).toEqual([30_000]); // one timer: one chain
    expect(load).toHaveBeenCalledTimes(2);
  });
  it("a wake while hidden doesn't ask", async () => {
    let hidden = false;
    const { p, load, timers } = rig({ hidden: () => hidden });
    p.start();
    await settle();
    expect(load).toHaveBeenCalledTimes(1);
    hidden = true;
    p.wake();
    await settle();
    expect(load).toHaveBeenCalledTimes(1);
    expect(timers.length).toBe(1);
  });
});
