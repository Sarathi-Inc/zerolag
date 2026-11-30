import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi, afterEach } from "vitest";
import { streamPreviewTaskEvents, taskWords, type Prd, type TaskEvent, type TaskPlan } from "@/lib/data";
import { PrdFields } from "@/components/studio/prd-panel";

const limits = { timeMinutes: 30, toolCalls: 150, costUsd: 2 };
const plan = (p: Partial<TaskPlan> = {}): TaskPlan => ({
  shape: "research", limits, concurrency: 3, itemConcurrency: 4, summary: false, ...p,
});

describe("taskWords", () => {
  it("words a research task", () => {
    expect(taskWords(plan())).toEqual([
      "Works on long tasks: research, writes a report",
      "Stops after 30 minutes, 150 searches/reads or $2.00, whichever comes first",
      "Tells you when it's done (webhook)",
    ]);
  });
  it("words a batch task", () => {
    expect(taskWords(plan({ shape: "batch" }))[0]).toBe("Works through a list, one item at a time (up to 4 at once)");
  });
  it("adds the summary line only for a batch with a summary", () => {
    expect(taskWords(plan({ shape: "batch", summary: true })).at(-1)).toBe("Ends with one short summary of all the items");
    expect(taskWords(plan({ shape: "batch" })).join(" ")).not.toContain("summary");
  });
});

function sse(chunks: string[]): Response {
  const enc = new TextEncoder();
  let i = 0;
  const body = new ReadableStream<Uint8Array>({
    pull(c) {
      if (i < chunks.length) c.enqueue(enc.encode(chunks[i++]));
      else c.close();
    },
  });
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

describe("streamPreviewTaskEvents", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("parses events across partial chunks, multi-line data, comments and markers", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      sse([
        ": keep-alive\n\nid: 1\nevent: no",
        "te\ndata: {\"text\":\"hi\"}\n\nid: 2\nevent: marker\ndata: {}\n\n",
        "id: 3\nevent: plan\ndata: {\"items\":\n",
        "data: [1]}\n\nid: 4\r\nevent: item_done\r\ndata: {\"index\":0}\r\n\r\n",
      ]),
    );
    vi.stubGlobal("fetch", fetchMock);
    const got: TaskEvent[] = [];
    const end = await streamPreviewTaskEvents("p 1", "t1", { lastEventId: "0", onEvent: (e) => got.push(e) });
    expect(end).toBe("ended");
    expect(got.map((e) => [e.seq, e.type])).toEqual([[1, "note"], [3, "plan"], [4, "item_done"]]);
    expect(got[1].data).toEqual({ items: [1] });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/projects/p%201/preview/tasks/t1/events");
    expect(init.headers["Last-Event-ID"]).toBe("0");
  });

  it("reports a dropped stream", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("network")));
    expect(await streamPreviewTaskEvents("p", "t", { onEvent: () => {} })).toBe("dropped");
  });

  it("is ended when the caller aborts", async () => {
    const ctl = new AbortController();
    ctl.abort();
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new DOMException("x", "AbortError")));
    expect(await streamPreviewTaskEvents("p", "t", { signal: ctl.signal, onEvent: () => {} })).toBe("ended");
  });
});

const prd = (over: Partial<Prd> = {}): Prd => ({
  version: 1, name: "A", job: "Does a job", template: "chat", input: "i", output: "o",
  rules: ["r"], outOfScope: [], tone: "t", examples: [], tools: [],
  modelTier: { tier: "small", reason: "small: easy", modelId: "m" }, ...over,
});
const html = (p: Prd) =>
  renderToStaticMarkup(createElement(PrdFields, { prd: p, tier: "small", onTier: null }));

describe("plan panel", () => {
  it("shows the task lines under Long task for a task plan", () => {
    const out = html(prd({ template: "task", task: plan({ shape: "batch" }) }));
    expect(out).toContain("Long task");
    expect(out).toContain("Stops after 30 minutes");
  });
  it("shows nothing for a chat plan", () => {
    expect(html(prd())).not.toContain("Long task");
  });
});
