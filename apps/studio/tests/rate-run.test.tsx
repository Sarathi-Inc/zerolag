import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { RateRunView, type RateRunViewProps } from "@/components/studio/rate-run";
import { rateRun } from "@/lib/data";
import { AGENT_TABS } from "@/components/studio/agent-tabs";

const noop = () => {};
const base: RateRunViewProps = { open: false, text: "", busy: false, done: null, error: null, onUp: noop, onDown: noop, onText: noop, onSend: noop };
const html = (o: Partial<RateRunViewProps> = {}) => renderToStaticMarkup(createElement(RateRunView, { ...base, ...o }));

afterEach(() => vi.unstubAllGlobals());

describe("RateRun", () => {
  it("shows both thumbs and no box at first", () => {
    const h = html();
    expect(h).toContain('aria-label="Good answer"');
    expect(h).toContain('aria-label="Bad answer"');
    expect(h).not.toContain("What should it have said?");
  });

  it("thumbs down reveals the correction box (max 2,000) with Send", () => {
    const h = html({ open: true });
    expect(h).toContain("What should it have said?");
    expect(h).toContain('maxLength="2000"');
    expect(h).toContain("Send");
  });

  it("shows the status text after sending, and errors as alerts", () => {
    expect(html({ done: "Turned into a test case" })).toContain("Turned into a test case");
    expect(html({ error: "Nope." })).toContain('role="alert"');
  });

  it("marks the chosen thumb as pressed and still allows re-rating", () => {
    const h = html({ rated: "down", done: "Saved" });
    expect(h).toContain('aria-label="Bad answer" aria-pressed="true"');
    expect(h).toContain('aria-label="Good answer" aria-pressed="false"');
    expect(h).not.toContain('disabled=""');
  });

  it("posts {runId, rating, correction, from} to the feedback route", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ statusText: "Turned into a test case" }), { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    const item = await rateRun("p1", { runId: "r1", rating: "down", correction: "Say hi", from: "test" });
    expect(item.statusText).toBe("Turned into a test case");
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/projects/p1/feedback");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ runId: "r1", rating: "down", correction: "Say hi", from: "test" });
  });
});

describe("tabs", () => {
  it("has the Feedback tab after Changes", () => {
    const slugs = AGENT_TABS.map((t) => t.slug) as string[];
    expect(slugs.indexOf("feedback")).toBe(slugs.indexOf("changes") + 1);
    expect(AGENT_TABS.find((t) => t.slug === "feedback")).toMatchObject({ label: "Feedback", path: "/feedback" });
  });
});
