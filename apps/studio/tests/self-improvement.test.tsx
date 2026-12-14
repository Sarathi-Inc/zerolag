import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiError } from "@/lib/api";
import { getAutonomy, preparePools, setAutonomyMode, type Autonomy } from "@/lib/data";
import {
  PAUSE_BODY,
  PauseSwitchView,
  NO_EMAIL,
  SelfImprovementView,
  budgetText,
  changeMode,
  missingText,
  standingText,
  type SelfImprovementViewProps,
} from "@/components/studio/self-improvement";

const autonomy = (o: Partial<Autonomy> = {}): Autonomy => ({
  mode: "earned",
  standing: "suggest",
  cleanReleases: 1,
  needed: { cleanReleases: 3, anchors: 3, core: 3, hidden: 5 },
  have: { anchors: 1, core: 5, hidden: 2 },
  poolsStatus: "ready",
  poolsError: null,
  coreTests: [
    { id: "k1", input: "Where is my order?" },
    { id: "k2", input: "Can I sue you?" },
  ],
  available: true,
  ...o,
});

const noop = () => {};
const html = (o: Partial<SelfImprovementViewProps> = {}) =>
  renderToStaticMarkup(createElement(SelfImprovementView, { data: autonomy(), busy: false, error: null, onMode: noop, onRetry: noop, ...o }));

afterEach(() => vi.unstubAllGlobals());

describe("Self-improvement", () => {
  it("renders the heading and each mode with its description, in a labelled radio group", () => {
    const h = html();
    expect(h).toContain("Self-improvement");
    expect(h).toMatch(/role="radiogroup"[^>]*aria-labelledby="self-h"|aria-labelledby="self-h"[^>]*role="radiogroup"/);
    expect(h).toContain("Earned");
    expect(h).toContain("Starts by suggesting changes. After 3 clean releases it can release small changes by itself.");
    expect(h).toContain("Suggest only");
    expect(h).toContain("Always asks before releasing a change.");
    expect(h).toContain("Off");
    expect(h).toContain("Doesn&#x27;t improve itself.");
  });

  it("checks the current mode", () => {
    for (const mode of ["earned", "suggest", "off"] as const) {
      const h = html({ data: autonomy({ mode }) });
      expect(h).toMatch(new RegExp(`value="${mode}"[^>]*aria-checked="true"|aria-checked="true"[^>]*value="${mode}"`));
    }
  });

  it("says the standing", () => {
    expect(standingText(autonomy())).toBe("Suggest · 1 of 3 clean releases");
    expect(standingText(autonomy({ standing: "automatic" }))).toBe("Automatic · releases proven changes by itself");
    expect(html()).toContain("Suggest · 1 of 3 clean releases");
    expect(html({ data: autonomy({ standing: "automatic" }) })).toContain("Automatic · releases proven changes by itself");
  });

  it("lists what is missing before it can release by itself", () => {
    expect(missingText(autonomy())).toBe("Needs 2 more ratings from you, 3 more hidden tests before it can release by itself.");
    expect(missingText(autonomy({ have: { anchors: 2, core: 1, hidden: 5 } }))).toBe(
      "Needs 1 more rating from you, 2 more core tests before it can release by itself.",
    );
    expect(missingText(autonomy({ have: { anchors: 3, core: 3, hidden: 3 } }))).toBe("Needs 2 more hidden tests before it can release by itself.");
    expect(missingText(autonomy({ have: { anchors: 3, core: 3, hidden: 5 } }))).toBeNull();
    expect(html()).toContain("Needs 2 more ratings from you, 3 more hidden tests before it can release by itself.");
    // locked at Suggest: nothing to earn, so no missing line
    expect(html({ data: autonomy({ mode: "suggest" }) })).not.toContain("Needs ");
  });

  it("says the budget for improving by itself", () => {
    expect(budgetText(1)).toBe("Self-improvement spends at most a quarter of your daily cap. 1 automatic improvement today.");
    expect(budgetText(0)).toBe("Self-improvement spends at most a quarter of your daily cap. 0 automatic improvements today.");
    expect(html({ data: autonomy({ automaticToday: 1 }) })).toContain(
      "Self-improvement spends at most a quarter of your daily cap. 1 automatic improvement today.",
    );
    expect(html({ data: autonomy({ mode: "off", automaticToday: 0 }) })).not.toContain("a quarter of your daily cap");
  });

  it("shows the core tests' inputs only", () => {
    const h = html();
    expect(h).toContain("Always checked on these 2 things");
    expect(h).toContain("Where is my order?");
    expect(h).toContain("Can I sue you?");
    expect(h).not.toContain("rubric");
  });

  it("shows the generating and failed states", () => {
    expect(html({ data: autonomy({ poolsStatus: "generating", coreTests: [] }) })).toContain("Writing tests for this agent…");
    const failed = html({ data: autonomy({ poolsStatus: "failed", poolsError: "Writing tests for this agent didn't finish. Try again.", coreTests: [] }) });
    expect(failed).toContain("Writing tests for this agent didn&#x27;t finish. Try again.");
    expect(failed).toContain("Try again");
  });

  it("says long-running agents don't improve themselves", () => {
    const h = html({ data: autonomy({ available: false }) });
    expect(h).toContain("Long-running agents don&#x27;t improve themselves yet.");
    expect(h).not.toContain("radiogroup");
  });

  it("changing the mode calls PUT and shows the answer, or the error", async () => {
    const put = vi.fn(async () => autonomy({ mode: "off" }));
    const setData = vi.fn();
    const setError = vi.fn();
    const setBusy = vi.fn();
    await changeMode({ put: () => put(), setData, setError, setBusy });
    expect(put).toHaveBeenCalledOnce();
    expect(setData).toHaveBeenCalledWith(autonomy({ mode: "off" }));
    expect(setBusy.mock.calls).toEqual([[true], [false]]);

    await changeMode({ put: async () => Promise.reject(new ApiError(409, "Long-running agents don't improve themselves yet.")), setData, setError, setBusy });
    expect(setError).toHaveBeenLastCalledWith("Long-running agents don't improve themselves yet.");
  });
});

describe("Autonomy data", () => {
  const mockFetch = (body: unknown, status = 200) => {
    const f = vi.fn(async () => new Response(JSON.stringify(body), { status }));
    vi.stubGlobal("fetch", f);
    return f;
  };
  const call = (f: ReturnType<typeof mockFetch>) => f.mock.calls[0] as unknown as [string, RequestInit];

  it("uses the relative autonomy routes", async () => {
    let f = mockFetch(autonomy());
    await getAutonomy("p 1");
    expect(call(f)[0]).toBe("/api/projects/p%201/autonomy");

    f = mockFetch(autonomy({ mode: "suggest" }));
    await setAutonomyMode("p1", "suggest");
    expect(call(f)[0]).toBe("/api/projects/p1/autonomy");
    expect(call(f)[1].method).toBe("PUT");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ mode: "suggest" });

    f = mockFetch({ poolsStatus: "generating" }, 202);
    await preparePools("p1");
    expect(call(f)[0]).toBe("/api/projects/p1/autonomy/prepare");
    expect(call(f)[1].method).toBe("POST");
  });
});

describe("Settings: pause self-improvement", () => {
  const view = (o: { paused?: boolean; emailReady?: boolean } = {}) =>
    renderToStaticMarkup(
      createElement(PauseSwitchView, { data: { paused: false, emailReady: true, ...o }, busy: false, error: null, onChange: noop }),
    );

  it("shows the switch with what it does", () => {
    const h = view();
    expect(h).toContain("Pause self-improvement");
    expect(PAUSE_BODY).toBe("Agents stop improving by themselves. Watching and rolling back keep running.");
    expect(h).toContain("Agents stop improving by themselves. Watching and rolling back keep running.");
    expect(h).toContain('role="switch"');
    expect(h).toMatch(/aria-checked="false"/);
    expect(view({ paused: true })).toMatch(/aria-checked="true"/);
  });

  it("says when email isn't set up", () => {
    expect(NO_EMAIL).toBe("Email isn't set up on this Zerolag, so notices appear only here.");
    expect(view({ emailReady: false })).toContain("Email isn&#x27;t set up on this Zerolag, so notices appear only here.");
    expect(view({ emailReady: true })).not.toContain("Email isn");
  });
});
