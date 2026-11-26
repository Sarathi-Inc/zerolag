import { describe, expect, test } from "vitest";
import { relativeTime } from "@/lib/time";

const now = new Date("2026-11-26T12:00:00Z");
const ago = (ms: number) => new Date(now.getTime() - ms).toISOString();

describe("relative time", () => {
  test("recent things read naturally", () => {
    expect(relativeTime(ago(20_000), now)).toBe("just now");
    expect(relativeTime(ago(5 * 60_000), now)).toBe("5 minutes ago");
    expect(relativeTime(ago(2 * 3600_000), now)).toBe("2 hours ago");
    expect(relativeTime(ago(26 * 3600_000), now)).toBe("yesterday");
    expect(relativeTime(ago(3 * 86400_000), now)).toBe("3 days ago");
  });

  test("the future reads forward", () => {
    expect(relativeTime(new Date(now.getTime() + 3 * 3600_000).toISOString(), now)).toBe("in 3 hours");
  });

  test("old things show the date", () => {
    expect(relativeTime("2026-01-05T10:00:00Z", now)).toMatch(/2026/);
  });

  test("nothing or garbage is a dash", () => {
    expect(relativeTime(null, now)).toBe("—");
    expect(relativeTime("not a date", now)).toBe("—");
  });
});
