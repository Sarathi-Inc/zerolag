import { describe, expect, it } from "vitest";
import { cronWords, routineWhen } from "@/lib/employees";

describe("cronWords", () => {
  it.each([
    ["0 8 * * 1", "Every Monday at 8:00"],
    ["30 7 * * 1-5", "Every weekday at 7:30"],
    ["0 9 * * *", "Every day at 9:00"],
    ["15 18 * * 1,4", "Every Monday and Thursday at 18:15"],
    ["0 8 * * 0", "Every Sunday at 8:00"],
    ["0 8 * * 7", "Every Sunday at 8:00"],
    ["0 6 1 * *", "On the 1st of every month at 6:00"],
    ["0 6 22 * *", "On the 22nd of every month at 6:00"],
    ["*/15 * * * *", "Every 15 minutes"],
    ["0 * * * *", "Every hour"],
    ["0 8 * 1 *", "On a custom schedule"],
    ["0 8 1 * 1", "On a custom schedule"],
    ["bad", "On a custom schedule"],
  ])("%s → %s", (cron, words) => {
    expect(cronWords(cron)).toBe(words);
  });
});

describe("routineWhen", () => {
  it("says new mail plainly and a schedule with its zone, never the cron line", () => {
    expect(routineWhen({ kind: "new_mail", cron: null, timezone: "UTC" })).toBe("Whenever a new email arrives");
    const words = routineWhen({ kind: "schedule", cron: "0 8 * * 1", timezone: "Asia/Kolkata" });
    expect(words).toBe("Every Monday at 8:00 (Asia/Kolkata time)");
    expect(words).not.toContain("*");
    expect(routineWhen({ kind: "schedule", cron: "0 8 * * 1", timezone: "UTC" })).toBe("Every Monday at 8:00 (UTC)");
  });
});
