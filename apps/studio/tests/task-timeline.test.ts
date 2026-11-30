import { describe, expect, it } from "vitest";
import type { TaskEvent } from "@/lib/data";
import { timeline } from "@/lib/task-timeline";

const ev = (seq: number, type: string, data: unknown): TaskEvent => ({ seq, type, data });

describe("timeline", () => {
  it("maps each event type to a plain entry and hides markers", () => {
    const entries = timeline([
      ev(1, "status", { status: "running" }),
      ev(2, "plan", { items: [{ text: "Search", status: "done" }, { text: "Write", status: "todo" }] }),
      ev(3, "marker", { key: "started:x" }),
      ev(4, "tool_call", { name: "web_search", ok: true }),
      ev(5, "tool_call", { name: "read_page", ok: false, error: "Timed out" }),
      ev(6, "note", { text: "Found three.", sources: ["https://a.example/x"] }),
      ev(7, "limit", { reason: "Reached the cost limit." }),
      ev(8, "status", { status: "stopped" }),
    ]);
    expect(entries.map((e) => [e.kind, e.text])).toEqual([
      ["status", "Running"],
      ["plan", "Plan: 1 of 2 steps done"],
      ["tool", "Searched the web"],
      ["tool", "Read a page"],
      ["note", "Found three."],
      ["limit", "Reached the cost limit."],
      ["status", "Stopped at a limit"],
    ]);
    expect(entries[3]).toMatchObject({ ok: false, detail: "Timed out" });
    expect(entries[4]).toMatchObject({ sources: ["https://a.example/x"] });
  });
  it("folds a run of finished items into one line", () => {
    const entries = timeline([
      ev(1, "item_done", { index: 0, status: "succeeded" }),
      ev(2, "item_done", { index: 1, status: "failed", error: "x" }),
      ev(3, "item_done", { index: 2, status: "succeeded" }),
      ev(4, "tool_call", { name: "calculator", ok: true }),
      ev(5, "item_done", { index: 3, status: "succeeded" }),
    ]);
    expect(entries.map((e) => e.text)).toEqual(["3 items done (1 failed)", "Calculated", "1 item done"]);
  });
  it("survives odd data", () => {
    expect(timeline([ev(1, "status", null), ev(2, "tool_call", { ok: true }), ev(3, "weird", {})])).toEqual([]);
  });
});
