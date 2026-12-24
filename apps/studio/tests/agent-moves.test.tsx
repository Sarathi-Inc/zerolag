import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  getAgentMoves,
  startAgentMove,
  startAgentTidy,
  type AgentMovesOverview,
} from "@/lib/data/admin";
import {
  AgentMovesView,
  INTRO,
  NO_DOCKER,
  countsLine,
  moveActions,
  pollWhileRunning,
} from "@/components/studio/admin/agent-moves";

const run = (over = {}) => ({
  id: "r1",
  kind: "move" as const,
  status: "done" as const,
  startedAt: "2026-12-24T10:00:00Z",
  finishedAt: "2026-12-24T10:01:00Z",
  counts: { moved: 1 },
  ...over,
});
const overview = (over: Partial<AgentMovesOverview> = {}): AgentMovesOverview => ({
  docker: true,
  pending: [
    { projectId: "p1", name: "Support bot", slug: "support", group: "container" },
    { projectId: "p2", name: "FAQ bot", slug: "faq", group: "copy_owed" },
    { projectId: "p3", name: "Old thing", slug: "old", group: "volume" },
  ],
  run: null,
  moves: [],
  move: null,
  ...over,
});
const row = {
  projectId: "p9",
  name: "Sales bot",
  group: "container" as const,
  outcome: "failed" as const,
  reason: "Its history couldn't be read, so it stays where it is.",
  counts: { runs: 12, memories: 3, tasks: 1 },
  finishedAt: "2026-12-24T10:01:00Z",
};
const noop = () => {};
const render = (data: AgentMovesOverview, extra = {}) =>
  renderToStaticMarkup(createElement(AgentMovesView, { data, onMove: noop, onMoveAll: noop, onTidy: noop, ...extra }));
const mockFetch = (body: unknown, status = 202) => {
  const f = vi.fn(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", f);
  return f;
};
const call = (f: ReturnType<typeof mockFetch>) => f.mock.calls[0] as unknown as [string, RequestInit];

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("agent moves view", () => {
  it("renders the intro, the pending list with group labels and the report", () => {
    const html = render(overview({ move: { run: run(), moves: [row] } }));
    expect(html).toContain(INTRO.replace(/'/g, "&#x27;"));
    for (const t of ["Support bot", "Container", "History to copy", "Old storage", "Move all"]) expect(html).toContain(t);
    expect(html).toContain("Sales bot");
    expect(html).toContain("Failed");
    expect(html).toContain("12 runs, 3 memories, 1 task");
    expect(html).toContain("Its history couldn&#x27;t be read");
  });

  it("keeps the move report after a tidy and shows the tidy result", () => {
    const tidy = run({ id: "r2", kind: "tidy", counts: { try_volumes: 2, orphan_containers: 0 } });
    const html = render(overview({ pending: [], run: tidy, moves: [], move: { run: run(), moves: [row] } }));
    expect(html).toContain("Sales bot");
    expect(html).toContain("Last tidy removed 2 Try volumes.");
  });

  it("disables Tidy while anything is pending and enables it when nothing is", () => {
    const tidyBtn = (html: string) => /<button[^>]*>Remove old storage<\/button>/.exec(html)![0];
    expect(tidyBtn(render(overview()))).toContain('disabled=""');
    expect(tidyBtn(render(overview({ pending: [] })))).not.toContain('disabled=""');
  });

  it("disables Move and Move all while a run is running", () => {
    const html = render(overview({ run: run({ status: "running", finishedAt: null }) }));
    expect(html.match(/<button[^>]*disabled=""/g)!.length).toBeGreaterThanOrEqual(5);
    expect(html).toContain("Moving…");
  });

  it("with no Docker shows the sentence and disables moving", () => {
    const html = render(overview({ docker: false }));
    expect(html).toContain(NO_DOCKER.replace(/'/g, "&#x27;"));
    expect(/<button[^>]*>Move all<\/button>/.exec(html)![0]).toContain('disabled=""');
  });
});

describe("agent moves data", () => {
  it("Move all posts an empty body; a row's Move posts its projectId", async () => {
    let f = mockFetch({ runId: "r1" });
    await startAgentMove();
    expect(call(f)[0]).toBe("/api/admin/agent-moves/move");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({});
    f = mockFetch({ runId: "r1" });
    await startAgentMove("p2");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ projectId: "p2" });
  });

  it("tidy posts to tidy and reads the overview", async () => {
    let f = mockFetch({ runId: "r3" });
    await startAgentTidy();
    expect(call(f)[0]).toBe("/api/admin/agent-moves/tidy");
    f = mockFetch(overview(), 200);
    expect((await getAgentMoves()).docker).toBe(true);
    expect(call(f)[0]).toBe("/api/admin/agent-moves");
  });
});

describe("polling and counts", () => {
  it("polls every 3 seconds while running and stops when done", async () => {
    vi.useFakeTimers();
    const running = overview({ run: run({ status: "running" }) });
    const done = overview({ run: run() });
    const load = vi.fn().mockResolvedValueOnce(running).mockResolvedValueOnce(done);
    const seen: AgentMovesOverview[] = [];
    pollWhileRunning(load, (o) => seen.push(o));
    await vi.advanceTimersByTimeAsync(2999);
    expect(load).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(load).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(3000);
    expect(load).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(9000);
    expect(load).toHaveBeenCalledTimes(2);
    expect(seen).toEqual([running, done]);
  });

  it("formats counts and leaves zeros out", () => {
    expect(countsLine({ runs: 1, memories: 0, tasks: 2 })).toBe("1 run, 2 tasks");
    expect(countsLine(null)).toBe("");
  });
});

describe("move actions", () => {
  const make = () => {
    const d = {
      busy: vi.fn(() => false),
      setBusy: vi.fn(),
      setError: vi.fn(),
      setConfirm: vi.fn(),
      reload: vi.fn(async () => undefined),
      startMove: vi.fn(async () => ({ runId: "r1" })),
      startTidy: vi.fn(async () => ({ runId: "r2" })),
    };
    return { d, a: moveActions(d) };
  };

  it("Tidy only opens the confirm; the tidy call waits for the confirm", async () => {
    const { d, a } = make();
    a.onTidy();
    await Promise.resolve();
    expect(d.setConfirm).toHaveBeenCalledWith(true);
    expect(d.startTidy).not.toHaveBeenCalled();
    await a.onConfirmTidy();
    expect(d.startTidy).toHaveBeenCalledTimes(1);
    expect(d.reload).toHaveBeenCalled();
  });

  it("Move all starts every move, then reloads so polling can start; a row's Move sends its id", async () => {
    const { d, a } = make();
    a.onMoveAll();
    await vi.waitFor(() => expect(d.reload).toHaveBeenCalledTimes(1));
    expect(d.startMove).toHaveBeenCalledWith();
    a.onMove("p2");
    await vi.waitFor(() => expect(d.reload).toHaveBeenCalledTimes(2));
    expect(d.startMove).toHaveBeenLastCalledWith("p2");
  });

  it("shows the API's sentence when a start is refused, and does nothing while busy", async () => {
    const { d, a } = make();
    d.startMove.mockRejectedValueOnce(new ApiError(409, "A move is already running.", true));
    a.onMoveAll();
    await vi.waitFor(() => expect(d.setError).toHaveBeenLastCalledWith("A move is already running."));
    d.busy.mockReturnValue(true);
    await a.onConfirmTidy();
    expect(d.startTidy).not.toHaveBeenCalled();
  });
});
