import { afterEach, describe, expect, it, vi } from "vitest";
import config from "../next.config";

describe("next.config", () => {
  it("lets a long builder turn finish through the /api rewrite (Next's default proxy timeout is 30 s)", () => {
    expect(config.experimental?.proxyTimeout).toBe(180_000);
  });

  it("sends the old addresses to their new homes, temporarily", async () => {
    const redirects = await config.redirects!();
    expect(redirects).toEqual([
      { source: "/integrations/:path*", destination: "/connections/:path*", permanent: false },
      { source: "/templates", destination: "/agents/new", permanent: false },
      { source: "/assistant", destination: "/delegate", permanent: false },
      { source: "/assistant/:thread", destination: "/delegate/:thread", permanent: false },
      { source: "/browser", destination: "/connections", permanent: false },
    ]);
  });

  describe("the e2e Delegate API rewrite", () => {
    afterEach(() => {
      vi.unstubAllEnvs();
    });
    const apiRules = async () => {
      const rules = (await config.rewrites!()) as { source: string; has?: unknown }[];
      return rules.filter((r) => r.source === "/api/:path*");
    };
    it("is off when the variable is unset: one /api rule", async () => {
      vi.stubEnv("E2E_DELEGATE_API_URL", undefined);
      const rules = await apiRules();
      expect(rules).toHaveLength(1);
      expect(rules[0].has).toBeUndefined();
    });
    it("is off in production even when the variable is set", async () => {
      vi.stubEnv("E2E_DELEGATE_API_URL", "http://localhost:8101");
      vi.stubEnv("NODE_ENV", "production");
      expect(await apiRules()).toHaveLength(1);
    });
    it("is on, behind the cookie, outside production when set", async () => {
      vi.stubEnv("E2E_DELEGATE_API_URL", "http://localhost:8101");
      vi.stubEnv("NODE_ENV", "development");
      const rules = await apiRules();
      expect(rules).toHaveLength(2);
      expect(rules[0].has).toEqual([{ type: "cookie", key: "zl-e2e-api", value: "delegate" }]);
    });
  });
});
