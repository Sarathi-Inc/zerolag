import { describe, expect, it } from "vitest";
import {
  HAND_OVER_HREF,
  feedHref,
  feedText,
  greeting,
  needLink,
  needsHeadline,
  needsHeadlineParts,
  teamLine,
  type FeedItem,
} from "@/lib/home";

const feed = (over: Partial<FeedItem>): FeedItem => ({
  at: "2026-12-12T09:00:00Z",
  kind: "job_done",
  agent_id: "prj_a",
  agent_name: "Support",
  thread_id: null,
  title: null,
  ...over,
});

describe("greeting", () => {
  it("follows the hour", () => {
    expect(greeting(9)).toBe("Good morning.");
    expect(greeting(14)).toBe("Good afternoon.");
    expect(greeting(19)).toBe("Good evening.");
    expect(greeting(4)).toBe("Good evening.");
  });
});

describe("needsHeadline", () => {
  it("words small counts and uses digits from ten", () => {
    expect(needsHeadline(0)).toBe("You're all caught up.");
    expect(needsHeadline(1)).toBe("One thing needs you.");
    expect(needsHeadline(3)).toBe("Three things need you.");
    expect(needsHeadline(12)).toBe("12 things need you.");
  });

  it("splits out the words to emphasise", () => {
    expect(needsHeadlineParts(3)).toEqual(["", "Three things", " need you."]);
    expect(needsHeadlineParts(0).join("")).toBe("You're all caught up.");
  });
});

describe("needLink", () => {
  it("approvals", () => {
    const l = needLink({ kind: "approvals", count: 2 });
    expect(l.title).toBe("2 approvals waiting");
    expect(l.href).toBe("/approvals");
    expect(l.cta).toBe("Review");
    expect(needLink({ kind: "approvals", count: 1 }).title).toBe("1 approval waiting");
  });

  it("proposal", () => {
    const l = needLink({ kind: "proposal", count: 1, agent_id: "prj_a", agent_name: "Support", passed: 18, total: 18 });
    expect(l).toEqual({
      title: "Support has an improvement ready",
      detail: "Passes 18 of 18 saved tests.",
      href: "/agents/prj_a/learning",
      cta: "Review",
    });
  });

  it("connection", () => {
    const l = needLink({ kind: "connection", count: 1, app: "gmail", label: "work" });
    expect(l.title).toBe("Gmail needs signing in again");
    expect(l.href).toBe("/connections");
    expect(l.cta).toBe("Open Connections");
  });

  it("memories", () => {
    const l = needLink({ kind: "memories", count: 2 });
    expect(l.title).toBe("2 new memories to check");
    expect(l.href).toBe("/memory");
    expect(l.cta).toBe("Open Memory");
    expect(needLink({ kind: "memories", count: 1 }).title).toBe("1 new memory to check");
  });

  it("stopped", () => {
    const l = needLink({ kind: "stopped", count: 1, agent_id: "prj_b", agent_name: "Invoices" });
    expect(l.title).toBe("Invoices stopped");
    expect(l.href).toBe("/agents/prj_b");
    expect(l.cta).toBe("Open");
  });

  it("delegate", () => {
    const l = needLink({ kind: "delegate", count: 1 });
    expect(l.title).toBe("Delegate is waiting for your OK");
    expect(l.href).toBe("/delegate");
    expect(l.cta).toBe("Open");
  });

  it("delegate says whether it waits for an OK, an answer, or both", () => {
    expect(needLink({ kind: "delegate", count: 2, oks: 2, asks: 0 }).title).toBe("Delegate is waiting for your OK");
    expect(needLink({ kind: "delegate", count: 1, oks: 0, asks: 1 }).title).toBe("Delegate has a question for you");
    expect(needLink({ kind: "delegate", count: 3, oks: 1, asks: 2 }).title).toBe("Delegate needs you");
    for (const n of [
      { oks: 2, asks: 0 },
      { oks: 0, asks: 1 },
      { oks: 1, asks: 1 },
    ]) {
      const l = needLink({ kind: "delegate", count: n.oks + n.asks, thread_id: "thr_q", ...n });
      expect(l.href).toBe("/delegate/thr_q");
      expect(l.detail).toMatch(/\.$/);
    }
    expect(needLink({ kind: "delegate", count: 1, oks: 0, asks: 1, thread_id: null }).href).toBe("/delegate");
  });

  it("delegate opens the task whose OK waits, when the API names it", () => {
    expect(needLink({ kind: "delegate", count: 2, thread_id: "thr_w" }).href).toBe("/delegate/thr_w");
    expect(needLink({ kind: "delegate", count: 2, thread_id: null }).href).toBe("/delegate");
  });

  it("every row has a detail sentence", () => {
    for (const n of [
      { kind: "delegate", count: 2 },
      { kind: "approvals", count: 1 },
      { kind: "proposal", count: 1, agent_id: "p", agent_name: "A", passed: null, total: null },
      { kind: "connection", count: 1, app: "slack", label: null },
      { kind: "memories", count: 1 },
      { kind: "stopped", count: 1, agent_id: "p", agent_name: "A" },
    ] as const) {
      expect(needLink(n).detail).toMatch(/\.$/);
    }
  });
});

describe("teamLine", () => {
  it("says so when there are no agents", () => {
    expect(teamLine({ employees: 0, working: 0, paused: 0, needs_you: 0, deployed: 0 })).toBe("No AI employees or deployed agents yet.");
  });

  it("joins the non-zero parts", () => {
    expect(teamLine({ employees: 4, working: 1, paused: 0, needs_you: 2, deployed: 2 })).toBe(
      "4 AI employees · 1 working · 2 need you · and 2 deployed agents",
    );
    expect(teamLine({ employees: 1, working: 0, paused: 1, needs_you: 1, deployed: 0 })).toBe(
      "1 AI employee · 1 paused · 1 needs you",
    );
    expect(teamLine({ employees: 0, working: 0, paused: 0, needs_you: 0, deployed: 1 })).toBe("1 deployed agent");
  });

  it("counts teams after the AI employees", () => {
    expect(teamLine({ employees: 4, working: 0, paused: 0, needs_you: 0, deployed: 2, teams: 1 })).toBe(
      "4 AI employees · 1 team · and 2 deployed agents",
    );
    expect(teamLine({ employees: 5, working: 1, paused: 0, needs_you: 0, deployed: 0, teams: 2 })).toBe(
      "5 AI employees · 2 teams · 1 working",
    );
    expect(teamLine({ employees: 2, working: 0, paused: 0, needs_you: 0, deployed: 0, teams: 0 })).toBe("2 AI employees");
  });

  it("adds the employees with new results", () => {
    expect(teamLine({ employees: 3, working: 1, paused: 0, needs_you: 0, deployed: 1 }, 2)).toBe(
      "3 AI employees · 1 working · 2 with new results · and 1 deployed agent",
    );
    expect(teamLine({ employees: 1, working: 0, paused: 0, needs_you: 0, deployed: 0 }, 0)).toBe("1 AI employee");
    // no employees, nothing to count
    expect(teamLine({ employees: 0, working: 0, paused: 0, needs_you: 0, deployed: 0 }, 1)).toBe(
      "No AI employees or deployed agents yet.",
    );
  });
});

describe("feedText", () => {
  it("writes each kind as a sentence", () => {
    expect(feedText(feed({ kind: "job_done" }))).toBe("Support finished a job.");
    expect(feedText(feed({ kind: "job_error" }))).toBe("Support stopped on an error.");
    expect(feedText(feed({ kind: "proposal" }))).toBe("Support proposed an improvement.");
    expect(feedText(feed({ kind: "version" }))).toBe("Support has a new version.");
    expect(feedText(feed({ kind: "revert" }))).toBe("Support went back to an earlier version.");
    expect(feedText(feed({ kind: "approval_approved" }))).toBe("You approved Support's request.");
    expect(feedText(feed({ kind: "approval_rejected" }))).toBe("You declined Support's request.");
  });

  it("falls back when the agent has no name", () => {
    expect(feedText(feed({ kind: "job_done", agent_name: null }))).toBe("An agent finished a job.");
    expect(feedText(feed({ kind: "approval_approved", agent_id: null, agent_name: null }))).toBe(
      "You approved a request.",
    );
  });
});

describe("delegate receipts", () => {
  it("say which task finished and open it", () => {
    const item = feed({ kind: "delegate_done", agent_name: "Delegate", thread_id: "t9", title: "Plan the offsite" });
    expect(feedText(item)).toBe("Delegate finished “Plan the offsite”.");
    expect(feedHref(item)).toBe("/delegate/t9");
  });
});

describe("feedHref", () => {
  it("links to the agent, or to Approvals", () => {
    expect(feedHref(feed({ kind: "job_done", agent_id: "prj_a" }))).toBe("/agents/prj_a");
    expect(feedHref(feed({ kind: "approval_approved" }))).toBe("/approvals");
    expect(feedHref(feed({ kind: "approval_rejected", agent_id: null }))).toBe("/approvals");
    expect(feedHref(feed({ kind: "job_done", agent_id: null }))).toBe("/agents");
  });
  it("opens Learning for proposals and versions", () => {
    for (const kind of ["proposal", "version", "revert"] as const)
      expect(feedHref(feed({ kind, agent_id: "prj_a" }))).toBe("/agents/prj_a/learning");
  });
});

describe("Delegate's decided OKs", () => {
  it("say who asked and open Delegate (the task when the API names it), not Approvals", () => {
    const approved = feed({ kind: "approval_approved", agent_id: "prj_as", agent_name: "Delegate", thread_id: "t4" });
    expect(feedText(approved)).toBe("You approved Delegate's request.");
    expect(feedHref(approved)).toBe("/delegate/t4");
    const declined = feed({ kind: "approval_rejected", agent_id: "prj_as", agent_name: "Delegate", thread_id: null });
    expect(feedText(declined)).toBe("You declined Delegate's request.");
    expect(feedHref(declined)).toBe("/delegate");
    expect(feedHref(feed({ kind: "approval_approved", agent_id: "prj_a", agent_name: "Mailer" }))).toBe("/approvals");
  });
});

describe("hand something over", () => {
  it("opens Delegate", () => {
    expect(HAND_OVER_HREF).toBe("/delegate");
  });
});
