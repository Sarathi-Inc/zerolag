import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { AGENT_TABS } from "@/components/studio/agent-tabs";
import {
  ChangesList,
  checkText,
  goBackQuestion,
  learningIntro,
  NO_SAVED_TESTS,
  revertLabel,
  testsText,
} from "@/components/studio/project-changes";
import { canImprove } from "@/components/studio/improve-panel";
import { revertToVersion, type Changes, type Scorecard } from "@/lib/data";

const data: Changes = {
  current: 3,
  live: 2,
  versions: [
    { number: 3, kind: "build", summary: "Changed the tone", createdAt: "2026-12-08T10:00:00Z", planVersion: 3, casesPassed: 4, casesTotal: 5 },
    { number: 2, kind: "build", summary: "Added a rule", createdAt: "2026-12-07T10:00:00Z", planVersion: 2, casesPassed: 5, casesTotal: 5 },
    { number: 1, kind: "build", summary: "First plan", createdAt: "2026-12-06T10:00:00Z", planVersion: 1, casesPassed: 3, casesTotal: 3 },
  ],
  changes: [
    { id: "c1", kind: "version", summary: "Changed the tone", versionNumber: 3, createdAt: "2026-12-08T10:00:00Z" },
    { id: "c2", kind: "case_added", summary: "Added a saved test case.", versionNumber: null, createdAt: "2026-12-08T11:00:00Z" },
  ],
};

const html = (d: Changes) => renderToStaticMarkup(createElement(ChangesList, { data: d, busy: false, onRevert: () => {} }));

afterEach(() => vi.unstubAllGlobals());

describe("Changes list", () => {
  it("shows versions with tests, badges and revert buttons", () => {
    const h = html(data);
    expect(h).toContain("v3");
    expect(h).toContain("Tests: 4/5");
    expect(h).toContain("Live"); // v2 is deployed
    expect(h).toContain("Current"); // v3 is pinned but not deployed
    expect(h).toContain("Revert to v1");
    expect(h).toContain("Revert to v2"); // the live version can be reverted to when it isn't pinned
    expect(h).not.toContain("Revert to v3"); // the pinned one is already current
    expect(html({ ...data, current: 2 })).not.toContain("Revert to v2");
  });

  it("shows other changes as plain lines, newest first, without repeating versions", () => {
    const h = html(data);
    expect(h).toContain("Added a saved test case.");
    expect(h.indexOf("Added a saved test case.")).toBeLessThan(h.indexOf("Changed the tone"));
    expect(h.match(/Changed the tone/g)).toHaveLength(1);
  });

  it("asks before going back, naming the redeploy only for a live agent", () => {
    expect(goBackQuestion(1, true)).toBe("Go back to v1? Deployed agents are redeployed with it.");
    expect(goBackQuestion(1, false)).toBe("Go back to v1?");
    expect(testsText({ casesPassed: 1, casesTotal: 2 })).toBe("Tests: 1/2");
  });

  it("reverts through the API with the version", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(data), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    await revertToVersion("p 1", 1);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/projects/p%201/changes/revert");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ version: 1 });
  });

  it("has a Learning tab after Runs, and no Changes tab", () => {
    const slugs = AGENT_TABS.map((t) => t.slug) as string[];
    expect(slugs[slugs.indexOf("runs") + 1]).toBe("learning");
    expect(AGENT_TABS.find((t) => t.slug === "learning")).toEqual({ slug: "learning", label: "Learning", path: "/learning" });
    expect(slugs).not.toContain("changes");
  });
});

describe("an AI employee's Changes", () => {
  const emp: Changes = {
    current: 2,
    live: null,
    versions: [
      {
        number: 2,
        kind: "improve",
        summary: "Lists the senders",
        createdAt: "2026-12-10T10:00:00Z",
        planVersion: 1,
        casesPassed: 0,
        casesTotal: 0,
        improvement: { id: "i1", feedbackCount: 1, livePassed: 1, liveTotal: 2, candidatePassed: 2, candidateTotal: 2, approvedAt: null, diff: [] },
      },
      { number: 1, kind: "plan", summary: "First plan", createdAt: "2026-12-09T10:00:00Z", planVersion: 1, casesPassed: 0, casesTotal: 0 },
    ],
    changes: [],
  };

  it("has no deploy or build wording, and no empty test counts", () => {
    const h = renderToStaticMarkup(createElement(ChangesList, { data: emp, busy: false, onRevert: () => {}, employee: true }));
    expect(h).not.toMatch(/deploy/i);
    expect(h).not.toContain("Tests: 0/0");
    expect(h).toContain("Revert to v1");
    expect(learningIntro(true)).not.toMatch(/deploy|build/i);
    expect(learningIntro(false)).toContain("ready build");
  });

  it("offers no Revert to a version on an older plan (the server refuses it)", () => {
    const older: Changes = {
      ...emp,
      current: 3,
      versions: [
        { number: 3, kind: "plan", summary: "New plan", createdAt: "2026-12-11T10:00:00Z", planVersion: 2, casesPassed: 0, casesTotal: 0 },
        ...emp.versions,
      ],
    };
    const h = renderToStaticMarkup(createElement(ChangesList, { data: older, busy: false, onRevert: () => {}, employee: true }));
    expect(h).not.toContain("Revert to v2");
    expect(h).not.toContain("Revert to v1");
    // a built agent's versions on older plans can still be reverted to
    expect(html(data)).toContain("Revert to v1");
  });

  it("says Go back in an AI employee's Learning", () => {
    const h = renderToStaticMarkup(createElement(ChangesList, { data: emp, busy: false, onRevert: () => {}, employee: true, goBack: true }));
    expect(h).toContain("Go back to v1");
    expect(h).not.toContain("Revert to");
    expect(h).toContain('aria-label="Versions"');
    expect(revertLabel(4, true)).toBe("Go back to v4");
    expect(revertLabel(4, false)).toBe("Revert to v4");
    expect(goBackQuestion(1)).toBe("Go back to v1?");
    expect(goBackQuestion(1, true)).toBe("Go back to v1? Deployed agents are redeployed with it.");
    expect(learningIntro(true)).not.toMatch(/deploy|build/i);
    expect(NO_SAVED_TESTS).toBe("Saved tests aren't available for this kind of agent.");
  });

  it("can improve an AI employee", () => {
    expect(canImprove("employee")).toBe(true);
    expect(canImprove("task")).toBe(false);
  });

  it("shows the API's sentence when a revert is refused", async () => {
    const refusal = "That version used an older plan. Change the plan in the builder instead.";
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: refusal }), { status: 409 })));
    const { errorMessage } = await import("@/lib/api");
    const e = await revertToVersion("p", 1).catch((x: unknown) => x);
    expect(errorMessage(e, "Zerolag couldn't revert — try again.")).toBe(refusal);
  });
});


describe("Changes made by itself, and the rebuild check", () => {
  it("marks a change the agent made by itself, with its reason", () => {
    const h = html({
      ...data,
      changes: [
        {
          id: "c9",
          kind: "revert",
          summary: "Rolled back to v2 by itself: More runs failed on v3 than on v2.",
          versionNumber: 2,
          createdAt: "2026-12-09T10:00:00Z",
          actor: "agent",
          reason: "More runs failed on v3 than on v2.",
        },
      ],
    });
    expect(h.split("by itself").length - 1).toBe(1); // said once, not again after the summary
    expect(h).toContain("More runs failed on v3 than on v2.");
    // a change by itself whose summary doesn't say so gets the label
    const other = html({ ...data, changes: [{ id: "c7", kind: "version", summary: "x", versionNumber: 3, createdAt: "2026-12-09T10:00:00Z", actor: "agent", reason: null }, { id: "c6", kind: "case_added", summary: "Saved a test.", versionNumber: null, createdAt: "2026-12-09T10:00:00Z", actor: "agent", reason: null }] });
    expect(other).toContain("Saved a test. · by itself ·");
    // an owner's change says nothing more
    const own = html({ ...data, changes: [{ id: "c8", kind: "revert", summary: "Reverted to v1.", versionNumber: 1, createdAt: "2026-12-09T10:00:00Z", actor: "owner", reason: null }] });
    expect(own).not.toContain("by itself");
  });

  it("shows a rebuild's check warnings with the scorecard", () => {
    const checked: Changes = {
      ...data,
      versions: [
        {
          ...data.versions[0],
          check: {
            status: "done",
            warnings: ["core", "regression"],
            scorecard: { failed: ["core", "regression"], failedRule: "core" } as unknown as Scorecard,
          },
        },
        ...data.versions.slice(1),
      ],
    };
    const h = html(checked);
    expect(checkText(["core", "regression"])).toBe("Checked against your tests: a core test failed, it breaks tests that passed before.");
    expect(h).toContain("Checked against your tests: a core test failed, it breaks tests that passed before.");
    expect(h).toContain("See the scorecard");
    expect(html(data)).not.toContain("Checked against your tests");
  });
});
