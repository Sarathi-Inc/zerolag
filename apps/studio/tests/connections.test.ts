import { afterEach, describe, expect, it, vi } from "vitest";
import {
  accountsNote,
  addCustom,
  attentionText,
  attentionTitle,
  canReconnect,
  catalogPath,
  connectApp,
  customBody,
  disconnectConnection,
  disconnectText,
  flashFor,
  kindLabel,
  listConnections,
  nameList,
  needsAttention,
  refreshConnection,
  searchCatalog,
  statusChip,
  type Connection,
} from "@/lib/connections";

function stubFetch(body: unknown = {}, status = 200) {
  const fn = vi.fn(async () => new Response(status === 204 ? null : JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fn);
  return fn;
}
function call(fn: ReturnType<typeof stubFetch>) {
  const [path, init] = fn.mock.calls[0] as unknown as [string, RequestInit];
  return { path, method: init.method, body: init.body };
}

afterEach(() => vi.unstubAllGlobals());

const conn = (over: Partial<Connection>): Connection => ({
  id: "con_1",
  provider: "composio",
  app: "gmail",
  label: "Gmail",
  status: "active",
  has_secret: false,
  created_at: null,
  ...over,
});

describe("connections client", () => {
  it("builds paths, methods and bodies", async () => {
    const cases: [() => Promise<unknown>, string, string, string | undefined][] = [
      [() => listConnections(), "/api/connections", "GET", undefined],
      [() => searchCatalog("gma"), "/api/connections/catalog?query=gma", "GET", undefined],
      [() => connectApp("gmail"), "/api/connections/composio", "POST", '{"app":"gmail"}'],
      [() => refreshConnection("con_1"), "/api/connections/con_1/refresh", "POST", "{}"],
      [() => disconnectConnection("con_1"), "/api/connections/con_1", "DELETE", "{}"],
      [
        () => addCustom({ kind: "mcp", label: "Docs", address: "https://mcp.example.com/mcp" }),
        "/api/connections/custom",
        "POST",
        '{"kind":"mcp","label":"Docs","url":"https://mcp.example.com/mcp"}',
      ],
    ];
    for (const [run, path, method, body] of cases) {
      const fn = stubFetch({});
      await run();
      expect(call(fn)).toEqual({ path, method, body });
    }
  });

  it("encodes the search and cursor", () => {
    expect(catalogPath("")).toBe("/api/connections/catalog");
    expect(catalogPath("  a b ", "24")).toBe("/api/connections/catalog?query=a+b&cursor=24");
  });

  it("builds the custom body, leaving blanks out and keeping an empty prefix off", () => {
    expect(
      customBody({ kind: "http", label: " Billing ", address: " https://api.example.com ", authHeader: "X-Key", authPrefix: "", secret: " k " }),
    ).toEqual({ kind: "http", label: "Billing", base_url: "https://api.example.com", auth_header: "X-Key", secret: "k" });
    expect(customBody({ kind: "http", label: "B", address: "https://a.example.com", authPrefix: "Bearer " })).toEqual({
      kind: "http",
      label: "B",
      base_url: "https://a.example.com",
      auth_prefix: "Bearer ",
    });
    expect(customBody({ kind: "mcp", label: "D", address: "https://m.example.com", authHeader: "ignored", secret: "" })).toEqual({
      kind: "mcp",
      label: "D",
      url: "https://m.example.com",
    });
  });
});

describe("status mapping", () => {
  it("names the four chips", () => {
    expect(statusChip("active").label).toBe("Connected");
    expect(statusChip("expired").label).toBe("Needs reconnecting");
    expect(statusChip("pending").label).toBe("Connecting…");
    expect(statusChip("error").label).toBe("Error");
  });
  it("only app connections that are not active can be signed in again", () => {
    expect(canReconnect(conn({ status: "expired" }))).toBe(true);
    expect(canReconnect(conn({ status: "error" }))).toBe(true);
    expect(canReconnect(conn({ status: "active" }))).toBe(false);
    expect(canReconnect(conn({ provider: "http", status: "expired" }))).toBe(false);
  });
  it("labels the kinds", () => {
    expect([kindLabel("composio"), kindLabel("http"), kindLabel("mcp")]).toEqual(["App", "API key", "MCP server"]);
  });
});

describe("the Connections page's words", () => {
  const one = [{ agent_id: "prj_1", name: "First helper" }];
  const three = [...one, { agent_id: "prj_2", name: "Second" }, { agent_id: "prj_3", name: "Third" }];

  it("puts expired and broken accounts under Needs attention", () => {
    expect(needsAttention(conn({ status: "expired" }))).toBe(true);
    expect(needsAttention(conn({ status: "error" }))).toBe(true);
    expect(needsAttention(conn({ status: "active" }))).toBe(false);
    expect(needsAttention(conn({ status: "pending" }))).toBe(false);
  });
  it("joins names in plain English", () => {
    expect(nameList([])).toBe("");
    expect(nameList(["A"])).toBe("A");
    expect(nameList(["A", "B"])).toBe("A and B");
    expect(nameList(["A", "B", "C"])).toBe("A, B and C");
  });
  it("says what is wrong and who is waiting on it", () => {
    expect(attentionTitle(conn({ status: "expired" }))).toBe("Gmail: sign-in expired");
    expect(attentionTitle(conn({ status: "error" }))).toBe("Gmail: not working");
    expect(attentionText(conn({ used_by: one }))).toBe("First helper can't use it until then. Reconnect it to carry on.");
    expect(attentionText(conn({}))).toBe("No agent uses it yet. Reconnect it to carry on.");
    expect(attentionText(conn({ provider: "http", used_by: [] }))).toBe(
      "No agent uses it yet. Remove it and add it again to carry on.",
    );
  });
  it("names who would stop working on Disconnect", () => {
    expect(disconnectText(conn({ used_by: one }))).toBe(
      "First helper uses it and will stop being able to. You can connect it again later.",
    );
    expect(disconnectText(conn({ used_by: three }))).toBe(
      "First helper, Second and Third use it and will stop being able to. You can connect it again later.",
    );
    expect(disconnectText(conn({ used_by: [] }))).toBe("No agent uses it. You can connect it again later.");
    expect(disconnectText(conn({}))).toBe("No agent uses it. You can connect it again later.");
  });
  it("counts accounts and apps", () => {
    expect(accountsNote([conn({})])).toBe("1 account in 1 app");
    expect(accountsNote([conn({}), conn({ id: "con_2" }), conn({ id: "con_3", app: "slack" })])).toBe("3 accounts in 2 apps");
  });
});

describe("the notice after returning from the sign-in", () => {
  const p = (q: string) => new URLSearchParams(q);
  it("reads connected and failed", () => {
    expect(flashFor(p("connected=gmail"))).toEqual({ tone: "success", text: "the app is connected." });
    expect(flashFor(p("connected=gmail"), [{ app: "gmail", label: "Gmail" }])?.text).toBe("Gmail is connected.");
    expect(flashFor(p("failed=slack"))?.tone).toBe("error");
    expect(flashFor(p("failed=connection"))?.text).toMatch(/sign-in link/);
    expect(flashFor(p(""))).toBeNull();
    // only slug-shaped values are shown: nothing a crafted link can word itself
    expect(flashFor(p("connected=Your%20account%20is%20locked"))).toBeNull();
    expect(flashFor(p("failed=%3Cb%3Ex%3C%2Fb%3E"))).toBeNull();
  });
});
