import { describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: unknown }) =>
    createElement("a", { href, ...rest }, children as never),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: () => {}, replace: () => {} }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("sonner", () => ({ toast: () => {} }));

import {
  ConfigBox,
  CreateTokenForm,
  NewTokenBox,
  TokenList,
} from "@/components/studio/settings/personal-access";
import {
  DELEGATE_WARNING,
  REVOKE_TOKEN_CONFIRM,
  TOKEN_SHOWN_ONCE,
  canCreate,
  claudeCodeConfig,
  dateBounds,
  expiryFields,
  expiryWords,
  reachWords,
  sortTokens,
  type PersonalToken,
} from "@/lib/personal-tokens";
import { HistoryListView } from "@/components/studio/delegate/history-list";
import { DelegateTaskView } from "@/components/studio/delegate/delegate-task";
import type { ThreadSummary } from "@/lib/assistant";

const token = (over: Partial<PersonalToken> = {}): PersonalToken => ({
  id: "ptk1",
  name: "Claude Code",
  all_employees: true,
  employee_ids: [],
  delegate: false,
  created_at: "2026-12-15T08:00:00Z",
  expires_at: "2027-03-15T08:00:00Z",
  last_used_at: null,
  ...over,
});

describe("personal tokens", () => {
  it("lists reach, Delegate, expiry and last use, with a Revoke button", () => {
    const out = renderToStaticMarkup(
      createElement(TokenList, {
        tokens: [token(), token({ id: "ptk2", name: "Cursor", all_employees: false, employee_ids: ["e1"], delegate: true })],
        names: { e1: "Sales helper" },
        busy: false,
        onRevoke: () => {},
      }),
    );
    expect(out).toContain("All AI employees");
    expect(out).toContain("Sales helper");
    expect(out).toContain("Delegate on");
    expect(out).toContain("Delegate off");
    expect(out).toContain("Never used");
    expect(out).toContain("Expires");
    expect(out).toContain('aria-label="Revoke Claude Code"');
  });
  it("shows an expired token as Expired, after the live ones", () => {
    const now = new Date("2026-12-15T12:00:00Z");
    const old = token({ id: "ptk0", name: "Old tool", expires_at: "2026-12-01T00:00:00Z" });
    const live = token();
    expect(expiryWords(old.expires_at, now)).toBe("Expired");
    expect(expiryWords(live.expires_at, now)).toMatch(/^Expires /);
    expect(sortTokens([old, live], now).map((t) => t.id)).toEqual(["ptk1", "ptk0"]);
    const out = renderToStaticMarkup(
      createElement(TokenList, { tokens: [old, live], names: {}, busy: false, onRevoke: () => {} }),
    );
    expect(out).toContain("Expired ·");
    expect(out).not.toContain("Expires Mon 1 Dec");
    expect(out.indexOf("Claude Code")).toBeLessThan(out.indexOf("Old tool"));
  });
  it("a token may reach only Delegate", () => {
    const f = { name: "Claude Code", all: false, chosen: [] as string[], delegate: false, expiry: "90" as const, date: "" };
    expect(canCreate(f)).toBe(false); // reaches nothing
    expect(canCreate({ ...f, delegate: true })).toBe(true); // Delegate only
    expect(canCreate({ ...f, chosen: ["e1"] })).toBe(true);
    expect(canCreate({ ...f, all: true })).toBe(true);
    expect(canCreate({ ...f, delegate: true, name: " " })).toBe(false);
    expect(canCreate({ ...f, delegate: true, expiry: "date" })).toBe(false);
  });
  it("names the reach in words", () => {
    expect(reachWords(token({ all_employees: false, employee_ids: ["x"] }), {})).toBe("An AI employee");
  });
  it("the config has a placeholder, never a real token", () => {
    const cfg = claudeCodeConfig("https://zl.example.com/");
    expect(JSON.parse(cfg)).toEqual({
      mcpServers: {
        zerolag: { type: "http", url: "https://zl.example.com/mcp", headers: { Authorization: "Bearer <your token>" } },
      },
    });
    expect(renderToStaticMarkup(createElement(ConfigBox, { baseUrl: "https://zl.example.com" }))).not.toContain("zlp_");
  });
  it("shows a new token once, with the warning", () => {
    const out = renderToStaticMarkup(
      createElement(NewTokenBox, { name: "Claude Code", plaintext: "zlp_secret", baseUrl: "https://zl.example.com", onDone: () => {} }),
    );
    expect(out).toContain("zlp_secret");
    expect(out).toContain("Copy it now: it won&#x27;t be shown again.");
    expect(TOKEN_SHOWN_ONCE).toBe("Copy it now: it won't be shown again.");
    expect(out.split("zlp_secret").length).toBe(2); // not in the config
  });
  it("the form carries the exact Delegate warning and the three expiries", () => {
    const out = renderToStaticMarkup(
      createElement(CreateTokenForm, { employees: [], busy: false, onCreate: () => {} }),
    );
    expect(DELEGATE_WARNING).toBe("Anything you could ask Delegate, this token can ask. Actions still wait for your approval.");
    expect(out).toContain("Anything you could ask Delegate, this token can ask. Actions still wait for your approval.");
    expect(out).toContain("In 30 days");
    expect(out).toContain("In 90 days");
    expect(out).toContain("On a date");
    expect(out).toMatch(/name="expiry"[^>]*checked=""[^>]*\/> In 90 days|checked=""[^>]*name="expiry"[^>]*\/> In 90 days/);
  });
  it("maps the expiry choice to the API's fields", () => {
    expect(expiryFields("30", "")).toEqual({ expires_in_days: 30 });
    expect(expiryFields("90", "")).toEqual({ expires_in_days: 90 });
    expect(expiryFields("date", "2027-01-31")).toEqual({ expires_at: "2027-01-31T23:59:59Z" });
  });
  it("bounds the expiry date from tomorrow to 364 days out", () => {
    expect(dateBounds(new Date("2026-12-15T22:00:00Z"))).toEqual({ min: "2026-12-16", max: "2027-12-14" });
    const form = createElement(CreateTokenForm, { employees: [], busy: false, onCreate: () => {} });
    expect(renderToStaticMarkup(form)).not.toContain('type="date"'); // only after "On a date"
  });
  it("words the revoke confirmation", () => {
    expect(REVOKE_TOKEN_CONFIRM).toBe(
      "Revoke this token? Your tools stop reaching Zerolag with it at once, and its tasks still waiting to start are cancelled. Tasks already running carry on.",
    );
  });
});

describe("outside Delegate threads", () => {
  const row: ThreadSummary = {
    id: "t1",
    title: "From outside: Plan my week.",
    updated_at: "2026-12-15T09:00:00Z",
    active: false,
    state: "done",
    outside: true,
    source: "From outside · Claude Code",
  };
  it("history rows show their source", () => {
    const out = renderToStaticMarkup(
      createElement(HistoryListView, {
        text: "",
        onText: () => {},
        q: "",
        data: { threads: [row], total: 1, page: 1, per: 25 },
        failed: false,
        onRetry: () => {},
        onPage: () => {},
        now: new Date("2026-12-15T12:00:00Z"),
      }),
    );
    expect(out).toContain("From outside · Claude Code");
  });
  it("opens read-only: no composer", () => {
    const props = {
      messages: [],
      job: { id: "j", status: "done" as const },
      isPrivate: false,
      totals: { spent: 0, seconds: 0 },
      steps: {},
      elapsed: 0,
      onSend: () => {},
      onStop: () => {},
      onNew: () => {},
    };
    const own = renderToStaticMarkup(createElement(DelegateTaskView, props));
    const out = renderToStaticMarkup(createElement(DelegateTaskView, { ...props, source: "From outside · Claude Code" }));
    expect(own).toContain("Ask for a change");
    expect(out).not.toContain("Ask for a change");
    expect(out).toContain("From outside · Claude Code");
  });
});
