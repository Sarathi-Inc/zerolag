import { describe, expect, it } from "vitest";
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
    ]);
  });
});
