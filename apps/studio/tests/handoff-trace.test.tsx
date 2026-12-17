import { describe, expect, it, vi } from "vitest";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/link", () => ({
  default: ({
    href,
    children,
    ...rest
  }: {
    href: string;
    children: ReactNode;
  }) => createElement("a", { href, ...rest }, children),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: () => {} }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("sonner", () => ({ toast: () => {} }));

import {
  HandoffTraceView,
  traceCountLine,
  traceRows,
} from "@/components/studio/handoff-trace";
import { DelegateTaskView } from "@/components/studio/delegate/delegate-task";
import { traceCloseHref } from "@/components/studio/employee/employee-chat";
import type { HandoffTrace, TraceHandoff } from "@/lib/data";

function hand(
  id: string,
  parent: string | null,
  over: Partial<TraceHandoff> = {},
): TraceHandoff {
  return {
    id,
    parent_handoff_id: parent,
    depth: parent ? 2 : 1,
    from: "Delegate",
    to: "Writer",
    kind: "employee",
    status: "done",
    request_preview: "Write the summary",
    cost_usd: "0.100000",
    send_back_of: null,
    created_at: "2026-12-17T10:00:00Z",
    ended_at: "2026-12-17T10:01:05Z",
    waited_on_approval: false,
    ...over,
  };
}

const TRACE: HandoffTrace = {
  root: {
    job_id: "job_root",
    agent: "Delegate",
    status: "done",
    spent_usd: "0.250000",
  },
  handoffs: [
    hand("h3", null, {
      send_back_of: "h1",
      created_at: "2026-12-17T10:05:00Z",
      cost_usd: "0.050000",
      ended_at: null,
      status: "running",
    }),
    hand("h1", null, { created_at: "2026-12-17T10:00:00Z" }),
    hand("h2", "h1", {
      from: "Writer",
      to: "Researcher",
      kind: "agent",
      request_preview: "Find three sources",
      created_at: "2026-12-17T10:00:30Z",
      cost_usd: "0.004000",
      waited_on_approval: true,
    }),
  ],
};

describe("hand-off trace", () => {
  it("lists the tree in order, depth 2 under its parent and a send-back beside it", () => {
    const rows = traceRows(TRACE);
    expect(rows.map((r) => [r.id, r.level])).toEqual([
      ["h1", 0],
      ["h2", 1],
      ["h3", 0],
    ]);
    expect(rows[0]).toMatchObject({
      from: "Delegate",
      to: "Writer",
      status: "Done",
      cost: "$0.10",
      time: "1 min 5 s",
      sentBack: true,
      waited: false,
    });
    expect(rows[1]).toMatchObject({
      from: "Writer",
      to: "Researcher",
      cost: "$0.0040",
      waited: true,
      sentBack: false,
    });
    expect(rows[2]).toMatchObject({
      status: "Running",
      time: "",
      sentBack: false,
    });
  });

  it("says how many hand-offs and what the task spent in all", () => {
    expect(traceCountLine(TRACE)).toBe("3 hand-offs · $0.40 in all");
    const out = renderToStaticMarkup(
      createElement(HandoffTraceView, { trace: TRACE }),
    );
    expect(out).toContain("Hand-offs");
    expect(out).toContain("3 hand-offs · $0.40 in all");
    expect(out).toContain("Sent back");
    expect(out).toContain("Waited for your approval");
    expect(out).toContain("Find three sources");
    expect(out.indexOf("Write the summary")).toBeLessThan(
      out.indexOf("Find three sources"),
    );
  });

  it("renders nothing with no trace or zero hand-offs", () => {
    expect(
      renderToStaticMarkup(createElement(HandoffTraceView, { trace: null })),
    ).toBe("");
    expect(
      renderToStaticMarkup(
        createElement(HandoffTraceView, { trace: { ...TRACE, handoffs: [] } }),
      ),
    ).toBe("");
  });

  it("renders a gone member as text, never a link", () => {
    const gone: HandoffTrace = {
      ...TRACE,
      handoffs: [hand("x", null, { to: "Old researcher" })],
    };
    const out = renderToStaticMarkup(
      createElement(HandoffTraceView, { trace: gone }),
    );
    expect(out).toContain("Old researcher");
    expect(out).not.toContain("<a ");
    expect(out).not.toContain("href=");
  });

  it("closes back to the agent when opened from a link", () => {
    const out = renderToStaticMarkup(
      createElement(HandoffTraceView, {
        trace: TRACE,
        closeHref: "/agents/prj_1",
      }),
    );
    expect(out).toContain('href="/agents/prj_1"');
    expect(out).toContain("Close");
  });

  it("closes a trace opened over an employee's thread back to that thread", () => {
    expect(traceCloseHref("prj_1", null, false)).toBe("/agents/prj_1");
    expect(traceCloseHref("prj_1", "th_1", false)).toBe(
      "/agents/prj_1?thread=th_1",
    );
    expect(traceCloseHref("prj_1", "th_h", true)).toBe(
      "/agents/prj_1?thread=th_h&handoff=1",
    );
  });

  it("adds no Hand-offs section to a Delegate task without hand-offs", () => {
    const out = renderToStaticMarkup(
      createElement(DelegateTaskView, {
        messages: [
          {
            id: "m1",
            role: "user",
            kind: "text",
            body: { text: "Summarise" },
            created_at: "2026-12-17T10:00:00Z",
            job_id: "j1",
          },
          {
            id: "m2",
            role: "assistant",
            kind: "result",
            body: { text: "Here it is" },
            created_at: "2026-12-17T10:01:00Z",
            job_id: "j1",
          },
        ],
        job: { id: "j1", status: "done" },
        isPrivate: false,
        totals: { spent: 0.1, seconds: 60 },
        elapsed: 60,
        steps: {},
        onSend: () => {},
        onStop: () => {},
        onNew: () => {},
      }),
    );
    expect(out).toContain("Here it is");
    expect(out).not.toContain("Hand-offs");
  });
});
