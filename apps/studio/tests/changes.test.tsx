import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { AGENT_TABS } from "@/components/studio/agent-tabs";
import { ChangesList, revertQuestion, testsText } from "@/components/studio/project-changes";
import { revertToVersion, type Changes } from "@/lib/data";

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

  it("asks before reverting, naming the redeploy only for a live agent", () => {
    expect(revertQuestion(1, true)).toBe("Revert to v1? Deployed agents are redeployed with it.");
    expect(revertQuestion(1, false)).toBe("Revert to v1?");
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

  it("has a Changes tab after Versions", () => {
    const slugs = AGENT_TABS.map((t) => t.slug);
    expect(slugs[slugs.indexOf("versions") + 1]).toBe("changes");
    expect(AGENT_TABS.find((t) => t.slug === "changes")).toEqual({ slug: "changes", label: "Changes", path: "/changes" });
  });
});
