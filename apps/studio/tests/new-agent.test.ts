import { describe, expect, it } from "vitest";
import { KINDS, NEW_AGENT_LEDE, newAgentHref, newTeamHref } from "@/lib/new-agent";

describe("New agent", () => {
  it("puts ⌘K's words in New agent's box, encoded, instead of starting an agent", () => {
    expect(newAgentHref("send me a weekly summary & more")).toBe(
      "/agents/new?prompt=send%20me%20a%20weekly%20summary%20%26%20more",
    );
    expect(newAgentHref("  trimmed  ")).toBe("/agents/new?prompt=trimmed");
    expect(newAgentHref("   ")).toBe("/agents/new");
    expect(newAgentHref()).toBe("/agents/new");
  });

  it("says what happens and what Zerolag builds", () => {
    expect(NEW_AGENT_LEDE).toBe(
      "Describe work that repeats. Zerolag asks a few questions, shows you the plan, then builds it and tests it. Nothing goes live until you approve.",
    );
    expect(KINDS.map((k) => k.title)).toEqual(["An AI employee", "A team", "A deployed agent"]);
    expect(KINDS[1].body).toBe(
      "A lead AI employee that hands parts of the work to others, reusing your agents and building the rest.",
    );
  });

  it("starts a team with the words already in the box", () => {
    expect(newTeamHref()).toBe(`/agents/new?prompt=${encodeURIComponent("Set up a team: ")}`);
  });
});
