import { beforeEach, describe, expect, it, vi } from "vitest";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) =>
    createElement("a", { href, ...rest }, children),
}));
vi.mock("sonner", () => ({ toast: () => {} }));

import {
  MAX_AGENT_SKILLS,
  NEWER_VERSION,
  SKILLS_EMPTY,
  SKILLS_OWNER_ONLY,
  SKILL_GONE,
  agentSkillsView,
  latestOf,
  type AgentSkillsState,
} from "@/components/studio/skills/agent-skills";
import { emptyLine, pickable, PICKER_ALL_ADDED, PICKER_EMPTY, PICKER_NO_MATCH } from "@/components/studio/skills/skill-picker";
import type { SkillSummary } from "@/lib/skills";

const lib = (name: string, version: number, over: Partial<SkillSummary> = {}): SkillSummary => ({
  name,
  description: `${name} d`,
  source: "yours",
  version,
  delegate_enabled: true,
  used_by: 0,
  pending_token_version: null,
  level: "owner",
  owner_id: null,
  shared_by: null,
  ...over,
});

const state = (over: Partial<AgentSkillsState> = {}): AgentSkillsState => ({
  pins: [{ name: "lead-follow-up", version: 1 }],
  library: [lib("lead-follow-up", 1)],
  busy: false,
  error: null,
  canEdit: true,
  ...over,
});
const html = (s: AgentSkillsState) => renderToStaticMarkup(agentSkillsView(s));
const esc = (t: string) => t.replace(/'/g, "&#x27;");

beforeEach(() => vi.clearAllMocks());

describe("an agent's Skills section", () => {
  it("lists each skill with its pinned version and a link to it", () => {
    const out = html(state());
    expect(out).toContain("lead-follow-up");
    expect(out).toContain("v1");
    expect(out).toContain('href="/skills/lead-follow-up"');
    expect(out).not.toContain(NEWER_VERSION);
    expect(out).toContain("Remove lead-follow-up");
  });
  it("shows Newer version with Update when a pin is behind", () => {
    const out = html(state({ library: [lib("lead-follow-up", 3)] }));
    expect(out).toContain(NEWER_VERSION);
    expect(out).toContain("Update lead-follow-up");
  });
  it("says a skill that is gone isn't available, and offers only Remove", () => {
    const out = html(state({ library: [] }));
    expect(out).toContain(esc(SKILL_GONE));
    expect(out).not.toContain("Update lead-follow-up");
    expect(out).toContain("Remove lead-follow-up");
  });
  it("is empty with an Add button", () => {
    const out = html(state({ pins: [] }));
    expect(out).toContain(SKILLS_EMPTY);
    expect(out).toContain("Add a skill");
  });
  it("is read-only for a collaborator", () => {
    const out = html(state({ canEdit: false, library: [lib("lead-follow-up", 3)] }));
    expect(out).toContain(esc(SKILLS_OWNER_ONLY));
    expect(out).not.toContain("Update lead-follow-up");
    expect(out).not.toContain("Remove lead-follow-up");
    expect(out).not.toContain("Add a skill");
  });
  it("stops adding at 20 skills and shows the API's sentence on a refusal", () => {
    const pins = Array.from({ length: MAX_AGENT_SKILLS }, (_, i) => ({ name: `s${i}`, version: 1 }));
    const out = html(state({ pins, error: "A change to this agent is waiting for approval. Approve or discard it first." }));
    expect(out).toContain("up to 20 skills");
    expect(out).toContain("waiting for approval");
    expect(out).toContain("disabled");
  });
  it("finds a skill's latest version", () => {
    expect(latestOf([lib("a", 4)], "a")).toBe(4);
    expect(latestOf([lib("a", 4)], "b")).toBeUndefined();
    expect(latestOf(null, "a")).toBeUndefined();
  });
});

describe("the skill picker", () => {
  const all = [lib("a", 1), lib("b", 1, { description: "Write replies" })];
  it("leaves out what the agent has and narrows by a search", () => {
    expect(pickable(all, ["a"], "").map((s) => s.name)).toEqual(["b"]);
    expect(pickable(all, [], "repl").map((s) => s.name)).toEqual(["b"]);
  });
  it("says why it is empty", () => {
    expect(emptyLine([], [], "")).toBe(PICKER_EMPTY);
    expect(emptyLine(all, ["a", "b"], "")).toBe(PICKER_ALL_ADDED);
    expect(emptyLine(all, [], "zzz")).toBe(PICKER_NO_MATCH);
  });
});
