import { describe, expect, it } from "vitest";
import { safeReturn, settings } from "../lib/auth";

describe("sign-in", () => {
  it("defaults to the local stack's realm and public client", () => {
    const s = settings("http://127.0.0.1:3000");
    expect(s.authority).toBe("http://127.0.0.1:8180/realms/agent-builder");
    expect(s.clientId).toBe("agent-builder");
    expect(s.redirectUri).toBe("http://127.0.0.1:3000/callback");
  });

  it("takes the deployment's realm and client from the environment", () => {
    const s = settings("https://builder.example.com", {
      NEXT_PUBLIC_OIDC_AUTHORITY: "https://id.example.com/realms/acme",
      NEXT_PUBLIC_OIDC_CLIENT_ID: "builder",
    });
    expect([s.authority, s.clientId]).toEqual(["https://id.example.com/realms/acme", "builder"]);
  });

  it("only ever returns to a path on this site", () => {
    expect(safeReturn("/builder/s1")).toBe("/builder/s1");
    for (const evil of ["https://evil.example", "//evil.example/x", "javascript:alert(1)", undefined, ""]) {
      expect(safeReturn(evil)).toBe("/");
    }
  });
});
