import { describe, expect, it } from "vitest";
import {
  BUILT_CHANGE_PLACEHOLDER,
  canChat,
  changeCard,
  deployCard,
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
  it("offers the button again when it failed", () => {
    const text = "The redeploy didn't finish. The previous version is still live.";
    expect(deployCard("failed", true)).toEqual({ tone: "problem", text, lines: [], action: "redeploy" });
    expect(deployCard("failed", false)).toMatchObject({ tone: "problem", text, action: "deploy" });
  });
});
