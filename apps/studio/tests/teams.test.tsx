import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement, type ReactElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { getTeamBuild, retryTeamBuild, type Prd, type TeamBuild, type TeamMemberView } from "@/lib/data";
import {
  Actions,
  APPROVE_TEAM,
  MEMBER_MISSING,
  MEMBER_NEW,
  MEMBER_YOURS,
  PlanCard,
  PrdFields,
  TeamSection,
  teamFromPlan,
  teamSummary,
} from "@/components/studio/prd-panel";
import {
  DEPLOY_HINT,
  TEAM_BUILDING,
  TEAM_FAILED_TITLE,
  TEAM_READY_TITLE,
  TEAM_RETRY_NOTE,
  TeamBuildProgress,
  approvedFooter,
  deploySentence,
  needsDeploy,
  teamMemberNote,
} from "@/components/studio/team-build";

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const render = (el: (p: any) => ReactElement | null, props: object) => renderToStaticMarkup(createElement(el, props));
const html = (t: string) => t.replace(/'/g, "&#x27;");
const noop = () => {};

afterEach(() => vi.unstubAllGlobals());

const base: Prd = {
  version: 1,
  name: "Writer",
  job: "Writes one announcement line.",
  template: "io",
  input: "A news item",
  output: "One line",
  rules: ["Keep it short"],
  outOfScope: ["Long posts"],
  tone: "Plain",
  examples: [{ input: "We launched", checks: ["mentions launch"] }],
  tools: [],
  modelTier: { tier: "small", reason: "small: a short job", modelId: "m" },
};

const lead: Prd = {
  ...base,
  name: "Newsroom lead",
  job: "Runs the newsroom.",
  template: "employee",
  employee: {
    role: { name: "Newsroom lead", goals: ["Ship a line a day"], instructions: "Ask the team." },
    apps: [],
    routines: [],
    knowledgeBases: [],
    approvals: "Nothing waits for approval.",
  },
  team: {
    members: [
      { role: "Writes the line", why: "It already does this.", agentId: "prj_copy" },
      { role: "Researches news", why: "Nothing you have does this.", draftKey: "research" },
    ],
    how: "The lead asks the researcher, then Copydesk.",
  },
};

const team: TeamMemberView[] = [
  {
    role: "Writes the line",
    why: "It already does this.",
    new: false,
    agentId: "prj_copy",
    name: "Copydesk",
    template: "io",
    found: true,
    ready: true,
    plan: null,
  },
  {
    role: "Researches news",
    why: "Nothing you have does this.",
    new: true,
    agentId: "prj_res",
    name: "News researcher",
    template: "chat",
    found: true,
    ready: false,
    plan: { ...base, name: "News researcher", template: "chat", job: "Finds today's news." },
  },
];

describe("the team plan", () => {
  it("lists reused and new members with why, and how they work together", () => {
    const out = render(PrdFields, { prd: lead, tier: "small", onTier: null, team });
    expect(out).toContain('data-testid="prd-field-team"');
    expect(out).toContain("Copydesk");
    expect(out).toContain(MEMBER_YOURS);
    expect(out).toContain("News researcher");
    expect(out).toContain(MEMBER_NEW);
    expect(out).toContain("Nothing you have does this.");
    expect(out).toContain("The lead asks the researcher, then Copydesk.");
  });

  it("a new member expands to its full plan, read only; a reused one has none", () => {
    const out = render(TeamSection, { members: team, how: "" });
    expect(out.match(/<details/g)).toHaveLength(1);
    const details = out.slice(out.indexOf("<details"), out.indexOf("</details>"));
    expect(details).toContain(html("Finds today's news."));
    expect(details).toContain('data-testid="prd-field-job"');
    // read only: no model size switch inside
    expect(details).not.toContain("Model size");
    expect(details).not.toContain("Copydesk");
  });

  it("marks a reused agent that is gone", () => {
    const out = render(TeamSection, { members: [{ ...team[0], found: false, name: null }], how: "" });
    expect(out).toContain(MEMBER_MISSING);
    expect(out).toContain("Writes the line");
  });

  it("falls back to the plan's own list, and the card sums it up", () => {
    expect(teamFromPlan(lead).map((m) => m.new)).toEqual([false, true]);
    expect(teamSummary(lead)).toBe("Team of 2 · 1 new");
    expect(render(PlanCard, { prd: lead, approved: false, onOpen: noop })).toContain("Team of 2 · 1 new");
    expect(render(PlanCard, { prd: base, approved: false, onOpen: noop })).not.toContain("Team of");
  });

  it("the approve button reads Approve team", () => {
    expect(render(Actions, { onApprove: async () => true, onRequestChanges: noop, approveLabel: APPROVE_TEAM })).toContain(
      `>${APPROVE_TEAM}</button>`,
    );
    expect(render(Actions, { onApprove: async () => true, onRequestChanges: noop })).toContain(">Approve</button>");
  });

  it("a drafted member points at its lead", () => {
    expect(teamMemberNote("Newsroom lead")).toBe(
      "This agent is part of Newsroom lead's team plan. Approve the team from Newsroom lead's plan.",
    );
  });
});

const steps = (over: Partial<TeamBuild> = {}): TeamBuild => ({
  status: "building",
  error: null,
  steps: [
    { name: "News researcher", kind: "chat", action: "build", status: "running", error: null, agentId: "prj_res" },
    { name: "Copydesk", kind: "io", action: "reuse", status: "done", error: null, agentId: "prj_copy" },
  ],
  ...over,
});

describe("the team build", () => {
  it("shows each member's step while it builds", () => {
    const out = render(TeamBuildProgress, { leadId: "prj_lead", leadName: "Newsroom lead", build: steps(), team, onRetry: noop, retrying: false });
    expect(out).toContain(TEAM_BUILDING);
    expect(out).toContain("News researcher");
    expect(out).toContain("Building");
    expect(out).toContain("Copydesk");
    expect(out).toContain("Done");
    expect(out).not.toContain("Try again");
  });

  it("on failure: the sentence and Try again", () => {
    const failed = steps({
      status: "failed",
      error: "News researcher couldn't be built: Some test cases still fail. Members built so far are kept; try again to continue.",
      steps: [{ ...steps().steps[0], status: "failed", error: "Some test cases still fail." }, steps().steps[1]],
    });
    const out = render(TeamBuildProgress, { leadId: "prj_lead", leadName: "Newsroom lead", build: failed, team, onRetry: noop, retrying: false });
    expect(out).toContain(TEAM_FAILED_TITLE);
    expect(out).toContain(html("News researcher couldn't be built"));
    expect(out).toContain(TEAM_RETRY_NOTE);
    expect(out).toContain(">Try again</button>");
  });

  it("ready: links to each new member and Deploy for the ones not deployed", () => {
    const ready = steps({ status: "ready", steps: steps().steps.map((s) => ({ ...s, status: "done" as const })) });
    const out = render(TeamBuildProgress, { leadId: "prj_lead", leadName: "Newsroom lead", build: ready, team, onRetry: noop, retrying: false });
    expect(out).toContain(TEAM_READY_TITLE);
    expect(out).toContain("Deploy News researcher so Newsroom lead can ask it.");
    expect(out).toContain('href="/agents/prj_res"');
    expect(out).toContain('href="/agents/prj_res/deploy"');
    expect(out).toContain(DEPLOY_HINT);
    expect(out).not.toContain('href="/agents/prj_copy/deploy"');
    expect(out).toContain('href="/agents/prj_lead"');
  });

  it("needsDeploy keeps undeployed chat and io members only", () => {
    expect(needsDeploy(team).map((m) => m.agentId)).toEqual(["prj_res"]);
    expect(needsDeploy([{ ...team[1], template: "employee" }])).toEqual([]);
    expect(needsDeploy(null)).toEqual([]);
  });

  it("reads and retries the team build over the projects API", async () => {
    const f = vi.fn(async () => new Response(JSON.stringify(steps()), { status: 200 }));
    vi.stubGlobal("fetch", f);
    await getTeamBuild("prj_lead");
    await retryTeamBuild("prj_lead");
    const calls = f.mock.calls as unknown as [string, RequestInit][];
    expect(calls[0][0]).toBe("/api/projects/prj_lead/team-build");
    expect(calls[1][0]).toBe("/api/projects/prj_lead/team-build/retry");
    expect(calls[1][1].method).toBe("POST");
  });
});

describe("what follows an approved plan", () => {
  const f = (over: Partial<Parameters<typeof approvedFooter>[0]>) =>
    approvedFooter({ approved: true, employee: true, teamLead: true, teamBuild: null, status: "ready", ...over });

  it("a team lead never shows the single build, and its note waits for a ready team", () => {
    expect(f({ teamBuild: "building", status: "building" })).toBeNull();
    expect(f({ teamBuild: "failed", status: "ready" })).toBeNull();
    expect(f({ teamBuild: null, status: "building" })).toBeNull(); // not loaded yet
    expect(f({ teamBuild: "ready", status: "building" })).toBeNull();
    expect(f({ teamBuild: "ready", status: "ready" })).toBe("employee-note");
  });

  it("a single employee shows its note; a chat or io agent its build; nothing before approval", () => {
    expect(f({ teamLead: false })).toBe("employee-note");
    expect(f({ teamLead: false, employee: false, status: "building" })).toBe("build");
    expect(f({ approved: false })).toBeNull();
    expect(f({ approved: false, teamLead: false, employee: false })).toBeNull();
  });

  it("the deploy sentence names the lead, like the server's", () => {
    expect(deploySentence(["A"], "Lead")).toBe("Deploy A so Lead can ask it.");
    expect(deploySentence(["A", "B", "C"], "Lead")).toBe("Deploy A, B and C so Lead can ask them.");
  });
});
