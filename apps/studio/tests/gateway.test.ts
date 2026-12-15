import { describe, expect, it } from "vitest";
import { gatewaySnippets } from "@/lib/gateway";

describe("gatewaySnippets", () => {
  const s = gatewaySnippets("https://api.example.com/gateway");

  it("points the Python client at the given gateway", () => {
    expect(s.python).toContain('base_url="https://api.example.com/gateway"');
    expect(s.python).toContain('os.environ["ZEROLAG_TOKEN"]');
  });

  it("points curl at the given gateway's messages endpoint", () => {
    expect(s.curl).toContain(
      "curl https://api.example.com/gateway/v1/messages",
    );
    expect(s.curl).toContain("$ZEROLAG_TOKEN");
  });

  it("never mentions localhost", () => {
    expect(s.python + s.curl).not.toContain("localhost");
  });
});
