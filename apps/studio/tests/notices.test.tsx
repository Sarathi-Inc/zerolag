import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { getSelfImprovement, listNotices, markAllNoticesRead, markNoticeRead, setSelfImprovementPaused, type Notice } from "@/lib/data";
import { feedHref, feedText, needLink, type FeedItem, type Need } from "@/lib/home";
import { NeedsYou } from "@/components/studio/home/needs-you";
import { RecentActivity, undoReleased } from "@/components/studio/home/recent-activity";
import { undoQuestion } from "@/components/studio/release-watch";

const notice: Notice = {
  id: "ntc_1",
  kind: "rolled_back",
  title: "Mailer rolled back to v1",
  body: "Mailer went back to v1 by itself.",
  projectId: "prj_1",
  createdAt: "2026-12-14T10:00:00Z",
  readAt: null,
};

const mockFetch = (body: unknown, status = 200) => {
  const f = vi.fn(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", f);
  return f;
};
const call = (f: ReturnType<typeof mockFetch>) => f.mock.calls[0] as unknown as [string, RequestInit];

afterEach(() => vi.unstubAllGlobals());

describe("Notices data", () => {
  it("lists notices, all or unread only", async () => {
    let f = mockFetch({ notices: [notice] });
    expect(await listNotices()).toEqual([notice]);
    expect(call(f)[0]).toBe("/api/notices");
    f = mockFetch({ notices: [] });
    expect(await listNotices({ unread: true })).toEqual([]);
    expect(call(f)[0]).toBe("/api/notices?unread=true");
  });

  it("marks one or all read", async () => {
    let f = mockFetch({ ok: true });
    await markNoticeRead("ntc 1");
    expect(call(f)[0]).toBe("/api/notices/ntc%201/read");
    expect(call(f)[1].method).toBe("POST");
    f = mockFetch({ ok: true });
    await markAllNoticesRead();
    expect(call(f)[0]).toBe("/api/notices/read-all");
    expect(call(f)[1].method).toBe("POST");
  });

  it("reads and sets the account's self-improvement switch", async () => {
    let f = mockFetch({ paused: false, emailReady: true });
    expect(await getSelfImprovement()).toEqual({ paused: false, emailReady: true });
    expect(call(f)[0]).toBe("/api/self-improvement");
    f = mockFetch({ paused: true, emailReady: true });
    await setSelfImprovementPaused(true);
    expect(call(f)[1].method).toBe("PUT");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ paused: true });
  });
});

describe("Notices on Home", () => {
  const need: Need = {
    kind: "notice",
    count: 1,
    notice_id: "ntc_1",
    notice_kind: "rolled_back",
    agent_id: "prj_1",
    agent_name: "Mailer",
    title: "Mailer rolled back to v1",
    body: "Mailer went back to v1 by itself.",
  };
  const item: FeedItem = {
    at: "2026-12-14T10:00:00Z",
    kind: "notice",
    agent_id: "prj_1",
    agent_name: "Mailer",
    title: "v2 of Mailer looks fine",
    notice_id: "ntc_2",
  };

  it("shows a notice in Needs you, opening the agent's Learning", () => {
    expect(needLink(need)).toEqual({
      title: "Mailer rolled back to v1",
      detail: "Mailer went back to v1 by itself.",
      href: "/agents/prj_1/learning",
      cta: "Open",
    });
    const h = renderToStaticMarkup(createElement(NeedsYou, { needs: [need] }));
    expect(h).toContain("Mailer rolled back to v1");
  });

  it("shows at most 10 notices in Needs you, and no See all link", () => {
    const many: Need[] = Array.from({ length: 12 }, (_, i) => ({ ...need, notice_id: `ntc_${i}`, title: `Notice ${i}` }));
    const approvals: Need = { kind: "approvals", count: 2 };
    const h = renderToStaticMarkup(createElement(NeedsYou, { needs: [approvals, ...many] }));
    expect(h).toContain("Notice 9");
    expect(h).not.toContain("Notice 10");
    expect(h).not.toContain("See all");
    expect(h.match(/<li/g)?.length).toBe(11); // the approvals and 10 notices
  });

  it("shows a report in the feed", () => {
    expect(feedText(item)).toBe("v2 of Mailer looks fine");
    expect(feedHref(item)).toBe("/agents/prj_1/learning");
    expect(renderToStaticMarkup(createElement(RecentActivity, { feed: [item] }))).toContain("v2 of Mailer looks fine");
  });

  it("shows a release by itself in the feed with Undo, and a promotion", async () => {
    const released: FeedItem = {
      ...item,
      title: "Mailer released v3 by itself",
      notice_id: "ntc_3",
      notice_kind: "released",
      undo_to: 2,
    };
    const promoted: FeedItem = { ...item, title: "Mailer now releases its own improvements", notice_id: "ntc_4", notice_kind: "promoted", undo_to: null };
    const h = renderToStaticMarkup(createElement(RecentActivity, { feed: [released, promoted] }));
    expect(h).toContain("Mailer released v3 by itself");
    expect(h).toContain("Mailer now releases its own improvements");
    expect(h.match(/>Undo</g)?.length).toBe(1);
    expect(undoQuestion(2)).toBe("Go back to v2? Automatic releases start over.");
    const f = mockFetch({ versions: [], changes: [] });
    await undoReleased(released);
    expect(call(f)[0]).toBe("/api/projects/prj_1/changes/revert");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ version: 2 });
  });

  it("keeps the needs-you notices: a change waiting, a builder request, the scorer", () => {
    for (const kind of ["needs_you", "builder_request", "judge_check"]) {
      const h = renderToStaticMarkup(createElement(NeedsYou, { needs: [{ ...need, notice_kind: kind, title: `T ${kind}` }] }));
      expect(h).toContain(`T ${kind}`);
    }
  });

  it("marks a notice read when it is opened", async () => {
    const { openNotice } = await import("@/lib/home");
    const f = mockFetch({ ok: true });
    openNotice("ntc_1");
    expect(call(f)[0]).toBe("/api/notices/ntc_1/read");
  });
});
