import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: unknown }) =>
    createElement("a", { href, ...rest }, children as never),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: () => {}, replace: () => {} }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("sonner", () => ({ toast: () => {} }));

import { ConnectionRequestView } from "@/components/studio/connections/connection-request";
import { CustomForm } from "@/components/studio/connections/custom-dialog";
import { TokenRequestsView } from "@/components/studio/approvals/token-requests";
import { Dialog } from "@/components/ui/dialog";
import type { Connection } from "@/lib/connections";
import {
  answerWithConnection,
  connectionRequestHref,
  decideTokenRequest,
  forgetConnect,
  getTokenRequest,
  pendingConnect,
  rememberConnect,
  requestParam,
  type TokenRequest,
} from "@/lib/token-requests";

const ask = (over: Partial<TokenRequest> = {}): TokenRequest => ({
  id: "trq_1",
  call: "request_connection",
  agent: { id: "p1", name: "Sales helper" },
  summary: "Connect Gmail for Sales helper",
  status: "pending",
  created_at: "2026-12-18T08:00:00Z",
  decided_at: null,
  result: null,
  error: null,
  token: "Claude Code",
  stale: false,
  changes: null,
  connection: { app: "gmail" },
  ...over,
});
const custom = (over: Partial<TokenRequest> = {}) =>
  ask({
    summary: "Add Billing API for Sales helper",
    connection: { kind: "http", label: "Billing API", address: "https://billing.example.com/v2" },
    ...over,
  });

const view = (request: TokenRequest, over: Record<string, unknown> = {}) =>
  renderToStaticMarkup(
    createElement(ConnectionRequestView, {
      request,
      appName: "Gmail",
      existing: [],
      busy: false,
      error: null,
      onConnect: () => {},
      onUse: () => {},
      onAddCustom: () => {},
      onDecline: () => {},
      ...over,
    }),
  );

function stubFetch(...bodies: unknown[]) {
  const fn = vi.fn(async () => new Response(JSON.stringify(bodies.shift() ?? {}), { status: 200 }));
  vi.stubGlobal("fetch", fn);
  return fn;
}
const sent = (fn: ReturnType<typeof stubFetch>, i: number) => {
  const [path, init] = fn.mock.calls[i] as unknown as [string, RequestInit];
  return { path, method: init?.method, body: init?.body ? JSON.parse(init.body as string) : undefined };
};

function memoryStorage() {
  const m = new Map<string, string>();
  return {
    getItem: (k: string) => m.get(k) ?? null,
    setItem: (k: string, v: string) => void m.set(k, v),
    removeItem: (k: string) => void m.delete(k),
  };
}

afterEach(() => vi.unstubAllGlobals());

describe("a connection request on the Connections page", () => {
  it("asks to connect a catalogue app, with Connect and Decline", () => {
    const h = view(ask());
    expect(h).toContain("Claude Code asks to connect Gmail for Sales helper");
    expect(h).toContain(">Connect Gmail<");
    expect(h).toContain(">Decline<");
  });
  it("asks to add the owner's own app, its words quoted as the AI tool's", () => {
    const h = view(custom(), { appName: null });
    expect(h).toContain("Claude Code asks to connect “Billing API” for Sales helper");
    expect(h).toContain("https://billing.example.com/v2");
    expect(h).toContain("The name and address came from Claude Code");
    expect(h).toContain(">Add the key<");
    expect(h).toContain(">Decline<");
    expect(h).not.toContain(">Connect");
  });
  it("renders a token's words as text, never markup", () => {
    const h = view(custom({ token: "<b>x</b>", connection: { kind: "mcp", label: "<img src=x>", address: "https://a.example.com" } }), {
      appName: null,
    });
    expect(h).not.toContain("<img");
    expect(h).not.toContain("<b>x");
    expect(h).toContain("&lt;img src=x&gt;");
  });
  it("offers a matching connection the owner already has", () => {
    const gmail = { id: "con_9", provider: "composio", app: "gmail", label: "Gmail", status: "active" } as Connection;
    const h = view(ask(), { existing: [gmail] });
    expect(h).toContain('aria-label="Use Gmail"');
  });
  it("a decided or stale request shows its state and no buttons", () => {
    for (const [r, words] of [
      [ask({ status: "approved" }), "Approved"],
      [ask({ status: "declined" }), "Declined"],
      [ask({ status: "expired" }), "Expired"],
      [ask({ status: "failed", error: "That connection isn't ready yet." }), "That connection isn&#x27;t ready yet."],
      [ask({ stale: true }), "Out of date"],
    ] as const) {
      const h = view(r);
      expect(h).toContain(words);
      expect(h).not.toContain("<button");
    }
  });
  it("the custom form is prefilled with kind, label and address, never a key", () => {
    const h = renderToStaticMarkup(
      createElement(
        Dialog,
        { open: true },
        createElement(CustomForm, {
          onAdded: () => {},
          onClose: () => {},
          prefill: { kind: "mcp", label: "Docs", address: "https://docs.example.com/mcp" },
        }),
      ),
    );
    expect(h).toContain('value="Docs"');
    expect(h).toContain('value="https://docs.example.com/mcp"');
    expect(h).toMatch(/value="mcp"[^>]*checked=""|checked=""[^>]*value="mcp"/);
    expect(h).toMatch(/id="custom-secret"[^>]*value=""|value=""[^>]*id="custom-secret"/);
  });
});

describe("answering a connection request", () => {
  it("reads one request", async () => {
    const fn = stubFetch(ask());
    expect((await getTokenRequest("trq_1")).connection).toEqual({ app: "gmail" });
    expect(sent(fn, 0).path).toBe("/api/token-requests/trq_1");
  });
  it("answers with the new connection's id once it is active", async () => {
    const fn = stubFetch({ id: "con_7", status: "active" }, ask({ status: "approved" }));
    const r = await answerWithConnection("trq_1", "con_7");
    expect(r?.status).toBe("approved");
    expect(sent(fn, 0)).toMatchObject({ path: "/api/connections/con_7/refresh", method: "POST" });
    expect(sent(fn, 1)).toEqual({ path: "/api/token-requests/trq_1/decision", method: "POST", body: { approve: true, connection_id: "con_7" } });
  });
  it("doesn't answer while the connection isn't ready", async () => {
    const fn = stubFetch({ id: "con_7", status: "pending" });
    expect(await answerWithConnection("trq_1", "con_7")).toBeNull();
    expect(fn).toHaveBeenCalledTimes(1);
  });
  it("declines with approve false and no connection", async () => {
    const fn = stubFetch(ask({ status: "declined" }));
    await decideTokenRequest("trq_1", false);
    expect(sent(fn, 0).body).toEqual({ approve: false });
  });
  it("remembers the sign-in it started for a request, across the app's redirect", () => {
    vi.stubGlobal("sessionStorage", memoryStorage());
    rememberConnect("trq_1", "con_7");
    expect(pendingConnect("trq_1")).toBe("con_7");
    expect(pendingConnect("trq_2")).toBeNull();
    forgetConnect();
    expect(pendingConnect("trq_1")).toBeNull();
  });
  it("works without storage", () => {
    vi.stubGlobal("sessionStorage", undefined);
    rememberConnect("trq_1", "con_7");
    expect(pendingConnect("trq_1")).toBeNull();
  });
  it("takes only a plain request id from the address", () => {
    expect(requestParam(new URLSearchParams("request=trq_ab-1_C"))).toBe("trq_ab-1_C");
    expect(requestParam(new URLSearchParams("request=../x"))).toBeNull();
    expect(requestParam(new URLSearchParams(""))).toBeNull();
    expect(connectionRequestHref("trq_1")).toBe("/connections?request=trq_1");
  });
});

describe("the From your AI tools card for a connection request", () => {
  it("links to the Connections page instead of Approve", () => {
    const h = renderToStaticMarkup(createElement(TokenRequestsView, { requests: [ask()], busy: new Set<string>(), onDecide: () => {} }));
    expect(h).toContain('href="/connections?request=trq_1"');
    expect(h).toContain("Open in Connections");
    expect(h).not.toContain(">Approve<");
    expect(h).toContain(">Decline<");
  });
});
