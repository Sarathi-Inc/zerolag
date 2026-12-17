import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => {
  const real = await importOriginal<typeof import("@/lib/api")>();
  return { ...real, api: (...args: unknown[]) => api(...args) };
});

import { ApiError } from "@/lib/api";
import { getCanAsk, getCanAskOptions, getTrace, setCanAsk, traceTotal, traceTree } from "@/lib/data";
import type { HandoffTrace, TraceHandoff } from "@/lib/data";

function hand(id: string, parent: string | null, over: Partial<TraceHandoff> = {}): TraceHandoff {
  return {
    id,
    parent_handoff_id: parent,
    depth: parent ? 2 : 1,
    from: "Delegate",
    to: "Writer",
    kind: "employee",
    status: "done",
    request_preview: "Write it",
    cost_usd: "0.100000",
    send_back_of: null,
    created_at: "2026-12-17T10:00:00Z",
    ended_at: "2026-12-17T10:01:00Z",
    waited_on_approval: false,
    ...over,
  };
}

const TRACE: HandoffTrace = {
  root: { job_id: "job_root", agent: "Delegate", status: "done", spent_usd: "0.250000" },
  handoffs: [
    hand("h3", null, { send_back_of: "h1", created_at: "2026-12-17T10:05:00Z", cost_usd: "0.050000" }),
    hand("h1", null, { created_at: "2026-12-17T10:00:00Z" }),
    hand("h2", "h1", { from: "Writer", to: "Researcher", kind: "agent", created_at: "2026-12-17T10:00:30Z", cost_usd: "0.004000" }),
  ],
};

describe("trace helpers", () => {
  it("totals the root's spend and every hand-off's cost, 2 decimals", () => {
    expect(traceTotal(TRACE)).toBe("0.40");
    expect(traceTotal({ ...TRACE, handoffs: [] })).toBe("0.25");
  });

  it("nests hand-offs under their parent in creation order; a send-back is a sibling", () => {
    const tree = traceTree(TRACE);
    expect(tree.map((n) => n.handoff.id)).toEqual(["h1", "h3"]);
    expect(tree[0].children.map((n) => n.handoff.id)).toEqual(["h2"]);
    expect(tree[0].children[0].children).toEqual([]);
    expect(tree[1].handoff.send_back_of).toBe("h1");
  });

  it("keeps a hand-off whose parent isn't listed at the top", () => {
    const tree = traceTree({ ...TRACE, handoffs: [hand("x", "gone")] });
    expect(tree.map((n) => n.handoff.id)).toEqual(["x"]);
  });
});

describe("hand-off client", () => {
  beforeEach(() => api.mockReset());

  it("reads and writes the Can ask list", async () => {
    const members = [{ project_id: "p2", name: "Writer", kind: "agent", job: "Writes", ready: true }];
    api.mockResolvedValue({ members });
    expect(await getCanAsk("p 1")).toEqual(members);
    expect(api).toHaveBeenLastCalledWith("/api/employees/p%201/can-ask");
    expect(await setCanAsk("p1", ["p2"])).toEqual(members);
    expect(api).toHaveBeenLastCalledWith("/api/employees/p1/can-ask", { method: "PUT", body: { member_ids: ["p2"] } });
    expect(await getCanAskOptions("p1")).toEqual(members);
    expect(api).toHaveBeenLastCalledWith("/api/employees/p1/can-ask/options");
  });

  it("reads a trace; not found is null, other errors throw", async () => {
    api.mockResolvedValueOnce(TRACE);
    expect(await getTrace("job_root")).toEqual(TRACE);
    expect(api).toHaveBeenLastCalledWith("/api/handoffs/trace/job_root");
    api.mockRejectedValueOnce(new ApiError(404, "Not found."));
    expect(await getTrace("job_x")).toBeNull();
    api.mockRejectedValueOnce(new ApiError(500, "Broken."));
    await expect(getTrace("job_y")).rejects.toThrow("Broken.");
  });
});
