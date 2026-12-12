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

describe("findPills", () => {
  it("puts the task waiting for an OK first, even when another runs", async () => {
    vi.mocked(listThreads).mockResolvedValue([summary("run", true), summary("wait", true), summary("old", false)]);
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
    vi.mocked(listThreads).mockResolvedValue([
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
    vi.mocked(listThreads).mockResolvedValue([{ ...summary("ask", false), updated_at: recent }]);
    vi.mocked(getThread).mockResolvedValue({
      id: "ask",
      title: "",
      messages: [{ id: "q", role: "assistant", kind: "question", body: { text: "Which city?" }, created_at: recent, job_id: "j" }],
      job: { id: "j", status: "done" },
    } as Thread);
    expect((await findPills()).map((p) => p.state)).toEqual(["asking"]);
  });
  it("is empty with nothing active and nothing new", async () => {
    vi.mocked(listThreads).mockResolvedValue([]);
    expect(await findPills()).toEqual([]);
  });
});
