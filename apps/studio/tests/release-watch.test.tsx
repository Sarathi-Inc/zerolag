import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { getAutonomy, resumeAutonomy, type ReleaseWatch } from "@/lib/data";
import {
  PAUSED_AFTER_ROLLBACKS,
  ReleaseWatchView,
  canUndo,
  undoQuestion,
  undoRelease,
  watchText,
  type ReleaseWatchViewProps,
} from "@/components/studio/release-watch";

const watch = (o: Partial<ReleaseWatch> = {}): ReleaseWatch => ({
  version: 4,
  previous: 3,
  kind: "rules",
  stage: "watching",
  runs: 12,
  runsNeeded: 30,
  startedAt: "2026-12-14T10:00:00Z",
  shadow: { done: 1, of: 3 },
  canary: { done: 2, of: 5 },
  ...o,
});

const noop = () => {};
const html = (o: Partial<ReleaseWatchViewProps> = {}) =>
  renderToStaticMarkup(createElement(ReleaseWatchView, { watch: watch(), paused: false, busy: false, onUndo: noop, onResume: noop, ...o }));

const mockFetch = (body: unknown, status = 200) => {
  const f = vi.fn(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", f);
  return f;
};
const call = (f: ReturnType<typeof mockFetch>, i = 0) => f.mock.calls[i] as unknown as [string, RequestInit];

afterEach(() => vi.unstubAllGlobals());

describe("Release watch", () => {
  it("says what each stage is doing", () => {
    expect(watchText(watch())).toBe("Watching v4 on real runs: 12 of 30. It goes back to v3 by itself if things get worse.");
    expect(watchText(watch({ kind: "owner" }))).toBe("Watching v4 on real runs: 12 of 30. Zerolag will tell you if things get worse.");
    expect(watchText(watch({ stage: "shadow" }))).toBe("v4 is trying the next 3 jobs alongside v3: 1 of 3 done. Nothing it does reaches outside.");
    expect(watchText(watch({ stage: "canary" }))).toBe("v4 is taking the next 5 jobs: 2 of 5 done.");
    expect(html()).toContain("Watching v4 on real runs: 12 of 30. It goes back to v3 by itself if things get worse.");
  });

  it("offers Undo only on the agent's own release once it is live", () => {
    expect(canUndo(watch())).toBe(true);
    expect(canUndo(watch({ stage: "canary" }))).toBe(true);
    expect(canUndo(watch({ stage: "shadow" }))).toBe(false); // not live yet
    expect(canUndo(watch({ kind: "owner" }))).toBe(false); // the owner's own change
    expect(canUndo(watch({ previous: null }))).toBe(false);
    expect(html()).toContain(">Undo<");
    expect(html({ watch: watch({ kind: "owner" }) })).not.toContain(">Undo<");
    expect(undoQuestion(3)).toBe("Go back to v3? Automatic releases start over.");
  });

  it("Undo calls the revert with the previous version", async () => {
    const f = mockFetch({ current: 3, live: null, versions: [], changes: [] });
    await undoRelease("p 1", watch());
    expect(call(f)[0]).toBe("/api/projects/p%201/changes/revert");
    expect(call(f)[1].method).toBe("POST");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ version: 3 });
  });

  it("shows the pause after rollbacks with Turn back on", async () => {
    const h = html({ watch: null, paused: true });
    expect(h).toContain(PAUSED_AFTER_ROLLBACKS);
    expect(PAUSED_AFTER_ROLLBACKS).toBe("Self-improvement is paused for this agent after two rollbacks in 14 days.");
    expect(h).toContain("Turn back on");
    expect(html({ watch: null, paused: false })).toBe("");

    const f = mockFetch({ pausedAfterRollbacks: false });
    await resumeAutonomy("p1");
    expect(call(f)[0]).toBe("/api/projects/p1/autonomy");
    expect(call(f)[1].method).toBe("PUT");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ resume: true });
    mockFetch({ watch: null });
    await getAutonomy("p1");
  });
});
