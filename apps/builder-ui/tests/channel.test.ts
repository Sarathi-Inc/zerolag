import { describe, expect, it } from "vitest";
import { channelName } from "@/lib/channel";

describe("channelName", () => {
  it("says where a run came from", () => {
    expect(channelName("mcp")).toBe("MCP");
    expect(channelName("a2a")).toBe("A2A");
    expect(channelName("rest")).toBe("API or UI");
    expect(channelName(undefined)).toBe("API or UI"); // runs from before #191
  });
});
