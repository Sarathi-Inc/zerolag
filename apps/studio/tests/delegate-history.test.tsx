import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: () => {}, replace: () => {} }),
  useSearchParams: () => new URLSearchParams(),
}));

import { listThreads, threadsQuery, type ThreadPage, type ThreadSummary } from "@/lib/assistant";
import { groupByDay, historyHref, pageParam, relativeTime, stateLabel } from "@/lib/delegate";
import {
  HISTORY_EMPTY,
  HISTORY_FAILED,
  HistoryListView,
  type HistoryViewProps,
} from "@/components/studio/delegate/history-list";

// Local times, so the grouping reads the same in any zone: Thursday 10 Dec 2026, 15:00.
const NOW = new Date(2026, 11, 10, 15, 0);
const at = (days: number, h = 9, m = 0) => new Date(2026, 11, 10 - days, h, m).toISOString();
const t = (id: string, updated_at: string, over: Partial<ThreadSummary> = {}): ThreadSummary => ({
  id,
  title: `Task ${id}`,
  updated_at,
  active: false,
  state: "done",
  ...over,
});

describe("groupByDay", () => {
  it("puts tasks under Today, Yesterday, This week and Earlier, keeping their order", () => {
    const threads = [
      t("a", at(0, 14)),
      t("b", at(0, 0, 5)),
      t("c", at(1, 23, 59)),
      t("d", at(3)),
      t("e", at(6)),
      t("f", at(7)),
      t("g", at(40)),
    ];
    expect(groupByDay(threads, NOW).map((g) => [g.label, g.threads.map((x) => x.id)])).toEqual([
      ["Today", ["a", "b"]],
      ["Yesterday", ["c"]],
      ["This week", ["d", "e"]],
      ["Earlier", ["f", "g"]],
    ]);
  });
  it("leaves empty groups out", () => {
    expect(groupByDay([t("x", at(10))], NOW).map((g) => g.label)).toEqual(["Earlier"]);
    expect(groupByDay([], NOW)).toEqual([]);
  });
});

describe("stateLabel", () => {
  it("names every state", () => {
    expect(stateLabel("done")).toBe("Done");
    expect(stateLabel("asking")).toBe("Needs your answer");
    expect(stateLabel("waiting")).toBe("Waiting for your OK");
    expect(stateLabel("working")).toBe("Working");
    expect(stateLabel("stopped")).toBe("Stopped");
    expect(stateLabel("error")).toBe("Didn't finish");
    expect(stateLabel("idle")).toBe("Not started");
    expect(stateLabel(undefined)).toBe("Not started");
  });
});

describe("relativeTime", () => {
  it("says minutes and hours today, weekday and time this week, the date before", () => {
    expect(relativeTime(new Date(2026, 11, 10, 14, 59, 40).toISOString(), NOW)).toBe("Just now");
    expect(relativeTime(at(0, 14, 50), NOW)).toBe("10 min ago");
    expect(relativeTime(at(0, 13, 0), NOW)).toBe("2 h ago");
    expect(relativeTime(at(3, 14, 20), NOW)).toBe("Mon 14:20");
    expect(relativeTime(at(7), NOW)).toBe("3 Dec");
    expect(relativeTime(new Date(2025, 11, 3).toISOString(), NOW)).toBe("3 Dec 2025");
  });
});

describe("history URLs", () => {
  it("keeps the search and page in the address, leaving defaults out", () => {
    expect(historyHref("", 1)).toBe("/delegate/history");
    expect(historyHref(" invoices ", 1)).toBe("/delegate/history?q=invoices");
    expect(historyHref("a&b", 3)).toBe("/delegate/history?q=a%26b&page=3");
    expect(pageParam(null)).toBe(1);
    expect(pageParam("2")).toBe(2);
    expect(pageParam("0")).toBe(1);
    expect(pageParam("1.5")).toBe(1);
    expect(pageParam("x")).toBe(1);
  });
});

describe("listThreads", () => {
  afterEach(() => vi.unstubAllGlobals());
  it("builds the query string", () => {
    expect(threadsQuery()).toBe("");
    expect(threadsQuery({ per: 100 })).toBe("?per=100");
    expect(threadsQuery({ page: 2, per: 25, q: " 100% done " })).toBe("?page=2&per=25&q=100%25+done");
    expect(threadsQuery({ page: 1, q: "  " })).toBe("");
  });
  it("calls the API with it and returns the page", async () => {
    const body: ThreadPage = { threads: [], total: 0, page: 2, per: 25 };
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => body });
    vi.stubGlobal("fetch", fetchMock);
    expect(await listThreads({ page: 2, per: 25, q: "brief" })).toEqual(body);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/assistant/threads?page=2&per=25&q=brief");
  });
});

const props: HistoryViewProps = {
  text: "",
  onText: () => {},
  q: "",
  data: null,
  failed: false,
  onRetry: () => {},
  onPage: () => {},
  now: NOW,
};
const view = (over: Partial<HistoryViewProps> = {}) => renderToStaticMarkup(createElement(HistoryListView, { ...props, ...over }));
const pageOf = (threads: ThreadSummary[], total = threads.length, page = 1): ThreadPage => ({ threads, total, page, per: 25 });

describe("HistoryListView", () => {
  it("shows the heading, the lede and the search box", () => {
    const out = view();
    expect(out).toContain(">History</h1>");
    expect(out).toContain("Every task you&#x27;ve handed to Delegate. Open one to see it or carry on.");
    expect(out).toContain('aria-label="Search your tasks"');
    expect(out).toContain('aria-busy="true"');
  });
  it("renders rows with their link, chip, time and Private badge", () => {
    const out = view({
      data: pageOf([
        t("a", at(0, 13), { state: "asking", private: true }),
        t("b", at(3, 14, 20), { title: "  ", state: "error" }),
      ]),
    });
    expect(out).toContain('href="/delegate/a"');
    expect(out).toContain("Task a");
    expect(out).toContain("Needs your answer");
    expect(out).toContain("Private");
    expect(out).toContain("2 h ago");
    expect(out).toContain('href="/delegate/b"');
    expect(out).toContain("Untitled task");
    expect(out).toContain("Didn&#x27;t finish");
    expect(out).toContain("Mon 14:20");
    expect(out).toContain(">Today</h2>");
    expect(out).toContain(">This week</h2>");
    expect(out).not.toContain(">Yesterday</h2>");
  });
  it("pages: Page X of Y, Previous and Next disabled at the ends", () => {
    const first = view({ data: pageOf([t("a", at(0))], 30, 1) });
    expect(first).toContain("Page 1 of 2");
    // Each pager button's opening tag, by its label.
    const button = (out: string, label: string) =>
      [...out.matchAll(/<button([^>]*)>((?:(?!<\/button>).)*)<\/button>/g)].find((m) => m[2].includes(label))?.[1] ?? "";
    expect(button(first, "Previous")).toContain('disabled=""');
    expect(button(first, "Next")).not.toContain('disabled=""');
    const last = view({ data: pageOf([t("a", at(0))], 30, 2) });
    expect(last).toContain("Page 2 of 2");
    expect(button(last, "Previous")).not.toContain('disabled=""');
    expect(button(last, "Next")).toContain('disabled=""');
  });
  it("says so when there are no tasks, or none match", () => {
    const none = view({ data: pageOf([]) });
    expect(none).toContain(HISTORY_EMPTY);
    expect(none).toContain("Hand something over");
    expect(none).toContain('href="/delegate"');
    expect(none).not.toContain("Page ");
    const miss = view({ q: "zebra", text: "zebra", data: pageOf([]) });
    expect(miss).toContain("No tasks match “zebra”.");
    expect(miss).not.toContain(HISTORY_EMPTY);
  });
  it("says it couldn't load, with Retry", () => {
    const out = view({ failed: true });
    expect(out).toContain("History couldn&#x27;t load. Try again.");
    expect(HISTORY_FAILED).toBe("History couldn't load. Try again.");
    expect(out).toContain("Retry");
    expect(out).not.toContain('aria-busy="true"');
  });
});
