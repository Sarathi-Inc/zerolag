import { describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: () => {} }) }));
vi.mock("sonner", () => ({ toast: () => {} }));
vi.mock("@/lib/assistant", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/assistant")>()),
  listThreads: vi.fn(),
  getThread: vi.fn(),
}));

import { getThread, listThreads, type Thread, type ThreadSummary } from "@/lib/assistant";
import { findPills } from "@/components/studio/delegate/delegate-ready";

const summary = (id: string, active: boolean): ThreadSummary => ({
  id,
  title: `Task ${id}`,
  updated_at: "2026-12-12T10:00:00Z",
  active,
});

/** The API's answer: one page of the newest tasks. */
const listed = (threads: ThreadSummary[]) =>
  vi.mocked(listThreads).mockResolvedValue({ threads, total: threads.length, page: 1, per: 100 });

describe("findPills", () => {
  it("puts the task waiting for an OK first, even when another runs", async () => {
    listed([summary("run", true), summary("wait", true), summary("old", false)]);
    vi.mocked(getThread).mockImplementation(
      async (id: string) =>
        ({ id, title: "", messages: [], job: { id: `j-${id}`, status: id === "wait" ? "waiting" : "running" } }) as Thread,
    );
    const pills = await findPills();
    expect(pills.map((p) => [p.id, p.state])).toEqual([
      ["wait", "waiting"],
      ["run", "working"],
    ]);
  });
  it("shows a task asking a question, saying so, first among the active", async () => {
    const recent = new Date(Date.now() - 60_000).toISOString();
    listed([
      summary("run", true),
      { ...summary("ask", false), updated_at: recent },
    ]);
    vi.mocked(getThread).mockImplementation(
      async (id: string) =>
        ({
          id,
          title: "",
          messages:
            id === "ask"
              ? [{ id: "q", role: "assistant", kind: "question", body: { text: "Which city?" }, created_at: recent, job_id: "j" }]
              : [],
          job: { id: `j-${id}`, status: id === "ask" ? "done" : "running" },
        }) as Thread,
    );
    const pills = await findPills();
    expect(pills.map((p) => [p.id, p.state])).toEqual([
      ["ask", "asking"],
      ["run", "working"],
    ]);
  });
  it("never shows a task asking a question as finished", async () => {
    const recent = new Date(Date.now() - 60_000).toISOString();
    listed([{ ...summary("ask", false), updated_at: recent }]);
    vi.mocked(getThread).mockResolvedValue({
      id: "ask",
      title: "",
      messages: [{ id: "q", role: "assistant", kind: "question", body: { text: "Which city?" }, created_at: recent, job_id: "j" }],
      job: { id: "j", status: "done" },
    } as Thread);
    expect((await findPills()).map((p) => p.state)).toEqual(["asking"]);
  });
  it("finds a question asked up to 7 days ago, among the 10 newest ended tasks", async () => {
    const ago = (days: number) => new Date(Date.now() - days * 86_400_000).toISOString();
    const asking = new Set(["six", "old"]);
    const quiet = Array.from({ length: 8 }, (_, i) => ({ ...summary(`q${i}`, false), updated_at: ago(1) }));
    listed([
      ...quiet,
      { ...summary("six", false), updated_at: ago(6) }, // the 9th newest: checked
      { ...summary("old", false), updated_at: ago(8) }, // past the window: never checked
    ]);
    vi.mocked(getThread).mockImplementation(
      async (id: string) =>
        ({
          id,
          title: "",
          messages: asking.has(id)
            ? [{ id: "q", role: "assistant", kind: "question", body: { text: "Which city?" }, created_at: ago(6), job_id: "j" }]
            : [],
          job: { id: `j-${id}`, status: asking.has(id) ? "done" : "stopped" },
        }) as Thread,
    );
    vi.mocked(getThread).mockClear();
    expect((await findPills()).map((p) => [p.id, p.state])).toEqual([["six", "asking"]]);
    expect(vi.mocked(getThread).mock.calls.map(([id]) => id)).not.toContain("old");
  });
  it("is empty with nothing active and nothing new", async () => {
    listed([]);
    expect(await findPills()).toEqual([]);
    // the newest 100, not the History page's 25
    expect(vi.mocked(listThreads)).toHaveBeenLastCalledWith({ per: 100 });
  });
});
