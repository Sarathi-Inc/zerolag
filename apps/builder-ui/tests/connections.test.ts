import { describe, expect, it } from "vitest";
import {
  callbackParams,
  specConnectors,
  statusText,
  unbound,
  whoFor,
  type Connection,
} from "@/lib/connections";

const base: Connection = {
  id: "c1",
  connector_id: "gmail",
  auth_type: "oauth2",
  display_name: "Mail",
  owner_principal_id: "alice",
  shared_with: null,
  created_by: "alice",
  scopes: [],
  status: "active",
  status_reason: null,
  health: "healthy",
  created_at: "2026-11-24T00:00:00Z",
  last_used_at: null,
  shared: false,
  can_manage: true,
  can_use: true,
};

describe("specConnectors", () => {
  it("lists the connectors that need a connection, not the platform's", () => {
    const spec = {
      connectors: {
        mail: { connector_id: "gmail" },
        memory: { connector_id: "platform" },
      },
    };
    expect(specConnectors(spec)).toEqual({ mail: "gmail" });
    expect(specConnectors({})).toEqual({});
  });
});

describe("unbound", () => {
  it("names the connectors with no connection yet", () => {
    expect(unbound({ mail: "gmail", chat: "slack" }, { mail: "c1" })).toEqual(["chat"]);
    expect(unbound({ mail: "gmail" }, { mail: "c1" })).toEqual([]);
  });
});

describe("whoFor", () => {
  it("says who a connection is for", () => {
    expect(whoFor(base, "alice")).toBe("You");
    const everyone = { ...base, owner_principal_id: null, shared: true };
    expect(whoFor(everyone, "alice")).toBe("Everyone in the tenant");
    expect(whoFor({ ...everyone, shared_with: ["bob", "dave"] }, "alice")).toBe(
      "Shared with bob, dave",
    );
  });
});

describe("statusText", () => {
  it("says what to do", () => {
    expect(statusText(base)).toBe("Connected");
    expect(statusText({ ...base, status: "needs_reauth" })).toMatch(/Sign in again/);
    expect(statusText({ ...base, status: "error", status_reason: "refused" })).toBe(
      "Failed: refused",
    );
  });
});

describe("callbackParams", () => {
  it("reads the provider's answer", () => {
    expect(callbackParams("?code=abc&state=xyz")).toEqual({ code: "abc", state: "xyz" });
    expect(callbackParams("?error=access_denied")).toEqual({ error: "access_denied" });
    expect(callbackParams("?error=access_denied&error_description=No")).toEqual({
      error: "access_denied: No",
    });
    expect(callbackParams("?code=abc")).toHaveProperty("error");
  });
});
