import { describe, expect, test } from "vitest";
import { markFor } from "@/lib/mark";

const local = [
  "big-pdf", "customer-feedback-sentiment", "customer-reply-approval", "customer-reply-webhook",
  "doc-reader", "document-digest", "feedback-sentiment-classifier", "file-echo", "helpdesk-chat",
  "invoice-pdf", "issue-summary-to-slack", "reply-approval", "support-chat", "support-triage",
  "urgent-ticket-triage", "weekly-report",
];

describe("agent marks", () => {
  test("the same agent always gets the same mark", () => {
    expect(markFor("support-triage")).toEqual(markFor("support-triage"));
  });

  test("the local agents spread over at least 5 pairs", () => {
    const pairs = new Set(local.map((id) => markFor(id).from));
    expect(pairs.size).toBeGreaterThanOrEqual(5);
  });

  test("an empty id still has a mark", () => {
    expect(() => markFor("")).not.toThrow();
    expect(markFor("").from).toMatch(/^#[0-9A-F]{6}$/i);
  });

  test("the angle is one of four", () => {
    for (const id of local) expect([45, 135, 200, 300]).toContain(markFor(id).angle);
  });

  test("each mark has a dark-mode pair", () => {
    const m = markFor("weekly-report");
    expect(m.darkFrom).toMatch(/^#[0-9A-F]{6}$/i);
    expect(m.darkTo).toMatch(/^#[0-9A-F]{6}$/i);
  });
});
