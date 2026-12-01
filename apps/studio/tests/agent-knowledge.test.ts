import { describe, expect, it } from "vitest";
import type { AgentKnowledge, ChecklistDocument } from "@/lib/knowledge";
import { InFlight, optimistic, summarize, summaryLine, withConnection, withDocument } from "@/components/studio/knowledge/checklist-math";

const doc = (id: string, enabled = true, status: ChecklistDocument["status"] = "ready"): ChecklistDocument => ({
  id, title: id, filename: id, status, error: null, quality: "ok", pages: 1, cost_usd: 0, created_at: "2026-01-01", enabled,
});
const k = (): AgentKnowledge => ({
  agent_id: "a",
  own: { id: "o", name: "Own", documents: [doc("o1"), doc("o2", false), doc("o3", true, "queued")] },
  connected: [
    { id: "c1", name: "C1", enabled: true, documents: [doc("c1a"), doc("c1b", false)] },
    { id: "c2", name: "C2", enabled: false, documents: [doc("c2a")] },
  ],
  available: [],
  scope_version: 1,
});

describe("summary line", () => {
  it("counts only indexed documents and honours both switches", () => {
    const s = summarize(k());
    expect(s).toEqual({ used: 2, total: 5, bases: 2 });
    expect(summaryLine(s)).toBe("Using 2 of 5 documents from 2 knowledge bases");
  });
  it("uses singular forms", () => {
    expect(summaryLine({ used: 1, total: 1, bases: 1 })).toBe("Using 1 of 1 document from 1 knowledge base");
  });
});

describe("optimistic toggle", () => {
  it("undoes only its own field and reports the error", async () => {
    let state = k();
    const errors: unknown[] = [];
    const ok = await optimistic(
      () => state,
      (v) => (state = v),
      (v) => withDocument(v, "o1", false),
      (v) => withDocument(v, "o1", true),
      async () => {
        // another switch changes while this request is pending
        state = withConnection(state, "c2", true);
        throw new Error("nope");
      },
      (e) => errors.push(e),
    );
    expect(ok).toBe(false);
    expect(state.own!.documents[0].enabled).toBe(true);
    expect(state.connected[1].enabled).toBe(true);
    expect(errors).toHaveLength(1);
  });
  it("keeps the change on success", async () => {
    let state = k();
    const ok = await optimistic(() => state, (v) => (state = v), (v) => withDocument(v, "o1", false), (v) => withDocument(v, "o1", true), async () => {}, () => {});
    expect(ok).toBe(true);
    expect(state.own!.documents[0].enabled).toBe(false);
  });
});

describe("in-flight keys", () => {
  it("blocks a second request for the same switch and reports busy", () => {
    const f = new InFlight();
    expect(f.busy).toBe(false);
    expect(f.start("doc:o1")).toBe(true);
    expect(f.start("doc:o1")).toBe(false);
    expect(f.has("doc:o1")).toBe(true);
    expect(f.busy).toBe(true);
    f.end("doc:o1");
    expect(f.has("doc:o1")).toBe(false);
    expect(f.busy).toBe(false);
  });
});
