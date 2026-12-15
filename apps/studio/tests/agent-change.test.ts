import { describe, expect, it } from "vitest";
import {
  BUILT_CHANGE_PLACEHOLDER,
  canChat,
  changeCard,
  OWNER_DEPLOYS,
  deployCard,
  deployEnd,
  warningSentence,
  type DraftChange,
} from "@/lib/agent-change";

const change = (o: Partial<DraftChange>): DraftChange => ({
  phase: "stable",
  version: 2,
  warnings: [],
  error: null,
  checked: true,
  deployed: true,
  ...o,
});

describe("canChat", () => {
  it("is open on a built agent", () => {
    expect(canChat({ status: "ready", change: null, hasReadyBuild: true })).toBe(true);
    expect(canChat({ status: "build_failed", change: null, hasReadyBuild: true })).toBe(true);
  });
  it("is closed while the first build runs or fails", () => {
    expect(canChat({ status: "building", change: null, hasReadyBuild: false })).toBe(false);
    expect(canChat({ status: "build_failed", change: null, hasReadyBuild: false })).toBe(false);
    expect(canChat({ status: "ready", change: null, hasReadyBuild: false })).toBe(false);
  });
  it("is closed while a change builds or is checked", () => {
    expect(canChat({ status: "ready", change: change({ phase: "building" }), hasReadyBuild: true })).toBe(false);
    expect(canChat({ status: "ready", change: change({ phase: "checking" }), hasReadyBuild: true })).toBe(false);
  });
});

describe("changeCard", () => {
  it("has the placeholder", () => expect(BUILT_CHANGE_PLACEHOLDER).toBe("Describe a change to this agent"));
  it("is null without a change or while it waits for approval", () => {
    expect(changeCard(null)).toBeNull();
    expect(changeCard(change({ phase: "waiting" }))).toBeNull();
  });
  it("stable and deployed offers Redeploy", () => {
    expect(changeCard(change({}))).toEqual({
      tone: "ok",
      text: "This change passed its checks.",
      lines: [],
      action: "redeploy",
    });
  });
  it("stable and never deployed offers Deploy", () => {
    expect(changeCard(change({ deployed: false }))).toMatchObject({ tone: "ok", action: "deploy" });
  });
  it("unchecked says so and still offers the deploy", () => {
    const text = "The change built, but your saved tests weren't checked.";
    expect(changeCard(change({ checked: false }))).toMatchObject({ tone: "ok", text, action: "redeploy" });
    expect(changeCard(change({ checked: false, deployed: false }))).toMatchObject({ text, action: "deploy" });
  });
  it("a collaborator can't deploy: no Deploy or Redeploy, and the owner is named", () => {
    for (const deployed of [true, false]) {
      expect(changeCard(change({ deployed }), false)).toMatchObject({
        tone: "ok",
        action: null,
        lines: [OWNER_DEPLOYS],
      });
    }
    expect(changeCard(change({ phase: "unstable", warnings: ["core"] }), false)).toMatchObject({ action: "fix" });
  });
  it("checking is progress", () => {
    expect(changeCard(change({ phase: "checking" }))).toEqual({
      tone: "progress",
      text: "Checking the change against your saved tests…",
      lines: [],
      action: null,
    });
  });
  it("building is progress with no action", () => {
    expect(changeCard(change({ phase: "building" }))).toMatchObject({ tone: "progress", action: null });
  });
  it("unstable lists the warnings and asks what to fix", () => {
    const c = changeCard(change({ phase: "unstable", warnings: ["core", "quality"] }));
    expect(c).toMatchObject({ tone: "problem", text: "This change needs another look.", action: "fix" });
    expect(c?.lines).toEqual(["A core test that passed before now fails.", "Answers scored lower than before."]);
  });
  it("failed shows the error", () => {
    expect(changeCard(change({ phase: "failed", error: "The build broke." }))).toMatchObject({
      tone: "problem",
      lines: ["The build broke."],
      action: "fix",
    });
  });
  it("failed without an error still has a plain line", () => {
    const c = changeCard(change({ phase: "failed", error: null }));
    expect(c?.lines.length).toBe(1);
  });
});

describe("warningSentence", () => {
  it("names each rule", () => {
    expect(warningSentence("core")).toBe("A core test that passed before now fails.");
    expect(warningSentence("regression")).toBe("Tests that passed before now fail.");
    expect(warningSentence("quality")).toBe("Answers scored lower than before.");
    expect(warningSentence("cost_time")).toBe("It costs or takes over 20% more than before.");
    expect(warningSentence("whatever")).toBe("A saved test changed.");
  });
});

describe("deployCard", () => {
  it("shows progress with no button while deploying", () => {
    expect(deployCard("deploying", true)).toEqual({ tone: "progress", text: "Redeploying…", lines: [], action: null });
    expect(deployCard("deploying", false)).toEqual({ tone: "progress", text: "Deploying…", lines: [], action: null });
  });
  it("keeps the previous version live when the redeploy failed before replacing it", () => {
    expect(deployCard({ live: "previous", error: "Zerolag couldn't build your agent's image — try again." }, true)).toEqual({
      tone: "problem",
      text: "The redeploy didn't finish. The previous version is still live.",
      lines: ["Zerolag couldn't build your agent's image — try again."],
      action: "redeploy",
    });
  });
  it("says the agent is down when the new container failed", () => {
    expect(deployCard({ live: "none", error: "Your agent didn't start." }, true)).toEqual({
      tone: "problem",
      text: "The redeploy didn't finish, and the agent isn't running now.",
      lines: ["Your agent didn't start."],
      action: "redeploy",
    });
  });
  it("says deploy for a first deploy", () => {
    expect(deployCard({ live: "none", error: "Your agent didn't start." }, false)).toEqual({
      tone: "problem",
      text: "The deploy didn't finish.",
      lines: ["Your agent didn't start."],
      action: "deploy",
    });
    expect(deployCard({ live: "none", error: null }, false).lines).toEqual([]);
  });
});

describe("deployEnd", () => {
  it("is done when it runs with no error", () => {
    expect(deployEnd({ status: "running", error: null })).toBeNull();
  });
  it("keeps the previous version when it runs with an error", () => {
    expect(deployEnd({ status: "running", error: "Couldn't build." })).toEqual({ live: "previous", error: "Couldn't build." });
  });
  it("is down when it failed", () => {
    expect(deployEnd({ status: "failed", error: "Didn't start." })).toEqual({ live: "none", error: "Didn't start." });
    expect(deployEnd({ status: "failed", error: null })).toEqual({ live: "none", error: null });
  });
  it("is down when it stopped with an error", () => {
    expect(deployEnd({ status: "stopped", error: "It stopped." })).toEqual({ live: "none", error: "It stopped." });
  });
});
