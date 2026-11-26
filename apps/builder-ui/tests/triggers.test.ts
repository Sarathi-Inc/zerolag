import { describe, expect, it } from "vitest";
import {
  canTurnOn,
  checkedText,
  describeTrigger,
  firingText,
  stateText,
  triggerRows,
  type TriggerView,
} from "@/lib/triggers";

const on: TriggerView = {
  agent_id: "digest",
  name: "nightly",
  kind: "schedule",
  version: "1.0.0",
  owner: "olga",
  state: "on",
  paused_reason: null,
  failures: 0,
  authorized_until: "2026-12-25T00:00:00Z",
  next_firings: ["2026-11-26T03:30:00+00:00"],
  firings: [],
};

describe("triggers", () => {
  it("describes what a declared trigger does", () => {
    expect(describeTrigger({ schedule: { cron: "0 9 * * 1-5", timezone: "Asia/Kolkata" } })).toBe(
      "On the schedule 0 9 * * 1-5 (Asia/Kolkata)",
    );
    expect(describeTrigger({ schedule: { cron: "0 * * * *" } })).toBe("On the schedule 0 * * * * (UTC)");
    expect(
      describeTrigger({
        gmail: { connector: "mail", labels: ["INBOX", "UNREAD"], subject_contains: "refund", every_minutes: 1 },
      }),
    ).toBe("For each new email labelled INBOX and UNREAD, about refund, checked every 1 minute");
    expect(describeTrigger({ gmail: { connector: "mail" } })).toBe(
      "For each new email labelled INBOX, checked every 5 minutes",
    );
  });

  it("pairs each declared trigger with the one turned on", () => {
    const rows = triggerRows({ weekly: { schedule: { cron: "0 9 * * 1" } }, nightly: {} }, [on]);
    expect(rows.map((r) => [r.name, r.view?.owner ?? null])).toEqual([
      ["nightly", "olga"],
      ["weekly", null],
    ]);
    expect(triggerRows(undefined, [on])).toEqual([]);
  });

  it("says when its owner's authorization is about to lapse", () => {
    expect(stateText(on, new Date("2026-11-25T00:00:00Z"))).toBe("On, as olga");
    expect(stateText(on, new Date("2026-12-22T00:00:00Z"))).toBe(
      "On, as olga, whose authorization lapses in 3 days: they resume it to renew",
    );
    expect(stateText({ ...on, state: "paused", paused_reason: "3 runs in a row failed" })).toBe(
      "Paused: 3 runs in a row failed",
    );
  });

  it("explains each firing", () => {
    const base = { scheduled_at: null, run_id: null, at: "" };
    expect(firingText({ ...base, outcome: "refused", reason: "no credit" })).toBe("Not started: no credit");
    expect(firingText({ ...base, outcome: "succeeded", reason: null })).toBe("The run succeeded");
  });

  it("knows who may turn one on", () => {
    expect(canTurnOn(["member"])).toBe(false);
    expect(canTurnOn(["operator", "member"])).toBe(true);
  });
});

describe("when a trigger last checked (#277)", () => {
  const now = new Date("2026-11-26T12:00:00Z");
  it("says nothing before its first poll", () => {
    expect(checkedText({ ...on, last_checked_at: null }, now)).toBeNull();
    expect(checkedText(on, now)).toBeNull();
  });
  it("says when, and what it found", () => {
    const at = (iso: string, what: string | null) =>
      checkedText({ ...on, last_checked_at: iso, last_check: what }, now);
    expect(at("2026-11-26T11:59:30Z", "nothing new")).toBe("Checked just now: nothing new.");
    expect(at("2026-11-26T11:55:00Z", "1 new matching email")).toBe(
      "Checked 5 min ago: 1 new matching email.",
    );
    expect(at("2026-11-26T09:00:00Z", null)).toBe("Checked 3 h ago.");
  });
});
