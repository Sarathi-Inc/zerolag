import { describe, expect, it } from "vitest";
import {
  TAKE_OVER_TEXT,
  isActive,
  loginNote,
  normalizeStartUrl,
  resultText,
  safeFrameUrl,
  showLiveView,
  showTakeover,
  statusChip,
} from "@/lib/browser";
import {
  approveButton,
  canAlwaysAllow,
  isEditable,
  isLoginRequest,
  itemTitle,
  permissionText,
  screenshotUrl,
  type ApprovalItem,
} from "@/lib/approvals";

describe("status chips", () => {
  it("words and tones", () => {
    expect(statusChip("running")).toEqual({ label: "Running", tone: "warning" });
    expect(statusChip("needs_you").label).toBe("Needs you");
    expect(statusChip("waiting_approval").label).toBe("Waiting for approval");
    expect(statusChip("done").tone).toBe("success");
    expect(statusChip("error").tone).toBe("danger");
    expect(statusChip("stopped").tone).toBe("muted");
  });
  it("knows what is active", () => {
    expect(isActive("needs_you")).toBe(true);
    expect(isActive("done")).toBe(false);
  });
});

describe("take over and live view", () => {
  it("shows the banner only when the run needs the person", () => {
    expect(showTakeover({ status: "needs_you" })).toBe(true);
    expect(showTakeover({ status: "running" })).toBe(false);
    expect(showTakeover({ status: "done" })).toBe(false);
    expect(TAKE_OVER_TEXT).toBe("I need you to take over in the live view.");
  });
  it("frames the live view only while active, and only over https", () => {
    expect(showLiveView({ status: "running", live_view_url: "https://x" })).toBe(true);
    expect(showLiveView({ status: "done", live_view_url: "https://x" })).toBe(false);
    expect(showLiveView({ status: "running", live_view_url: null })).toBe(false);
    expect(safeFrameUrl("javascript:alert(1)")).toBeNull();
    expect(safeFrameUrl("https://live.example/v")).toBe("https://live.example/v");
  });
  it("renders results as text and normalizes start pages", () => {
    expect(resultText({ answer: "<b>42</b>" })).toBe("<b>42</b>");
    expect(resultText(null)).toBeNull();
    expect(normalizeStartUrl("example.com/login")).toBe("https://example.com/login");
    expect(normalizeStartUrl("javascript:alert(1)")).toBeNull();
    expect(normalizeStartUrl("  ")).toBeNull();
  });
});

describe("approval card browser variant", () => {
  const step = (over: Partial<ApprovalItem> = {}): ApprovalItem => ({
    id: "i1",
    position: 0,
    app: "browser",
    action: "browser_commit",
    risk: "send",
    label: "click “Send” on example.com",
    selected: true,
    edited: false,
    status: "pending",
    error: null,
    has_screenshot: true,
    args: { host: "example.com", element: "button “Send”" },
    ...over,
  });
  it("has no Edit and no Always allow", () => {
    expect(isEditable(step())).toBe(false);
    expect(canAlwaysAllow({ agent_id: "a1" }, step())).toBe(false);
    const opts = [{ choice: "default" as const, sentence: "Always allow gmail: send email" }];
    expect(canAlwaysAllow({ agent_id: "a1" }, { ...step({ app: "gmail" }), always_allow_options: opts })).toBe(true);
  });
  it("points at the screenshot route and confirms payment", () => {
    expect(screenshotUrl("ap1", "i1")).toBe("/api/approvals/ap1/items/i1/screenshot");
    const pay = step({ risk: "pay" });
    expect(approveButton([pay], { i1: true }, true)).toEqual({ label: "Confirm payment", step: "confirm" });
  });
});

describe("saved-login requests and permissions", () => {
  it("names a saved-login request apart from a commit", () => {
    expect(isLoginRequest({ app: "browser", action: "use_login" })).toBe(true);
    expect(isLoginRequest({ app: "browser", action: "browser_commit" })).toBe(false);
    expect(itemTitle({ app: "browser", action: "use_login" })).toBe("Browser · Use a website login");
    expect(itemTitle({ app: "browser", action: "browser_commit" })).toBe("Browser · Commit a step");
    expect(itemTitle({ app: "gmail", action: "send_email" })).toBe("Gmail · Send email");
  });
  it("shows the API's label for a permission, never the saved login's id", () => {
    const login = { id: "spr_1", app: "browser", action: "use_login:brp_123", created_at: null, label: "Use your website login “Shop”" };
    expect(permissionText(login)).toBe("Use your website login “Shop”");
    expect(permissionText({ id: "spr_2", app: "gmail", action: "send_email", created_at: null })).toBe("Gmail · Send email");
  });
});

describe("website logins (on Connections)", () => {
  it("says when a login was last used", () => {
    expect(loginNote({ last_used_at: null })).toBe("Not used yet");
    expect(loginNote({ last_used_at: "not a date" })).toBe("Not used yet");
    expect(loginNote({ last_used_at: "2026-12-09T10:00:00Z" })).toMatch(/^Last used .+/);
  });
});
