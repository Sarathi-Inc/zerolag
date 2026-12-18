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
  OFFERED_PERMISSIONS,
  REVOKE_TOKEN_CONFIRM,
  TOKEN_SHOWN_ONCE,
  canCreate,
  claudeCodeConfig,
  defaultCap,
  curlExample,
  dateBounds,
  expiryFields,
  expiryWords,
  permissionWords,
  reachWords,
  sortTokens,
  type Permission,
  type PersonalToken,
} from "@/lib/personal-tokens";
import { HistoryListView } from "@/components/studio/delegate/history-list";
import { DelegateTaskView } from "@/components/studio/delegate/delegate-task";
import type { ThreadSummary } from "@/lib/assistant";

const token = (over: Partial<PersonalToken> = {}): PersonalToken => ({
  id: "ptk1",
  name: "Claude Code",
  permissions: ["read", "use"],
  all_agents: true,
  project_ids: [],
  daily_cap_usd: "10.00",
  confirm_risky: true,
  created_at: "2026-12-15T08:00:00Z",
  expires_at: "2027-03-15T08:00:00Z",
  last_used_at: null,
  requested_by: null,
  ...over,
});

describe("personal tokens", () => {
  it("lists permissions, reach, cap and expiry, with Activity and a Revoke button", () => {
    const out = renderToStaticMarkup(
      createElement(TokenList, {
        tokens: [token(), token({ id: "ptk2", name: "Cursor", all_agents: false, project_ids: ["e1"], permissions: ["delegate"], daily_cap_usd: "2.50" })],
        names: { e1: "Sales helper" },
        busy: false,
        onRevoke: () => {},
      }),
    );
    expect(out).toContain("All agents");
    expect(out).toContain("Sales helper");
    expect(out).toContain("Read, Use");
    expect(out).toContain("Delegate");
    expect(out).toContain("$10.00 a day");
    expect(out).toContain("$2.50 a day");
    expect(out).toContain("Never used");
    expect(out).toContain("Expires");
    expect(out).toContain("Activity");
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
  it("canCreate needs a permission, reach for read or use, a cap and a date", () => {
    const f = { name: "Claude Code", permissions: [] as Permission[], all: false, chosen: [] as string[], cap: "10.00", expiry: "90" as const, date: "" };
    expect(canCreate(f)).toBe(false); // no permission
    expect(canCreate({ ...f, permissions: ["use"] })).toBe(false); // no reach
    expect(canCreate({ ...f, permissions: ["read"] })).toBe(false);
    expect(canCreate({ ...f, permissions: ["read:sensitive"] })).toBe(false);
    expect(canCreate({ ...f, permissions: ["delegate"] })).toBe(true); // Delegate alone
    expect(canCreate({ ...f, permissions: ["use"], chosen: ["a1"] })).toBe(true);
    expect(canCreate({ ...f, permissions: ["read"], all: true })).toBe(true);
    expect(canCreate({ ...f, permissions: ["delegate"], name: " " })).toBe(false);
    expect(canCreate({ ...f, permissions: ["delegate"], cap: "" })).toBe(false);
    expect(canCreate({ ...f, permissions: ["delegate"], cap: "0" })).toBe(false);
    expect(canCreate({ ...f, permissions: ["delegate"], cap: "0.49" })).toBe(false); // below $0.50
    expect(canCreate({ ...f, permissions: ["delegate"], cap: "0.004" })).toBe(false); // sent as 0.00
    expect(canCreate({ ...f, permissions: ["delegate"], cap: "0.50" })).toBe(true);
    expect(canCreate({ ...f, permissions: ["delegate"], ownerCap: 5 })).toBe(false); // above the owner's
    expect(canCreate({ ...f, permissions: ["delegate"], cap: "5", ownerCap: 5 })).toBe(true);
    expect(canCreate({ ...f, permissions: ["delegate"], expiry: "date" })).toBe(false);
  });
  it("starts the cap at $10 or the owner's lower cap", () => {
    expect(defaultCap(null)).toBe("10.00");
    expect(defaultCap(25)).toBe("10.00");
    expect(defaultCap(2)).toBe("2.00");
    const out = renderToStaticMarkup(createElement(CreateTokenForm, { agents: [], busy: false, onCreate: () => {}, ownerCap: 2 }));
    expect(out).toContain('value="2.00"');
    expect(out).toContain("At most your own daily cap of $2.00, and at least $0.50");
  });
  it("names the reach in words", () => {
    expect(reachWords(token(), {})).toBe("All agents");
    expect(reachWords(token({ all_agents: false, project_ids: ["x", "y"] }), { x: "Sales helper" })).toBe("Sales helper, An agent");
    expect(reachWords(token({ all_agents: false, project_ids: [] }), {})).toBe("No agents");
  });
  it("offers eight permissions with the agreed words, in the server's order", () => {
    expect(OFFERED_PERMISSIONS.map((p) => p.value)).toEqual(["read", "read:sensitive", "build", "use", "approve", "delegate", "deploy", "admin"]);
    expect(OFFERED_PERMISSIONS[1].description).toBe(
      "Read details — also allowed actions and custom app addresses. Never secret values.",
    );
    expect(OFFERED_PERMISSIONS[5].description).toBe(
      "Delegate — ask Delegate. It can act across your account; actions still wait for your approval.",
    );
    expect(OFFERED_PERMISSIONS[3].description).toBe(
      "Use — give AI employees tasks and call your deployed agents. Agent calls count against your daily cap, not the token's.",
    );
  });
  it("curlExample builds the /v1/me line with no real token", () => {
    expect(curlExample("https://zl.example.com/")).toBe('curl -H "Authorization: Bearer <your token>" https://zl.example.com/v1/me');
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
  it("the form offers permissions, reach, cap, a locked risky-action box and the three expiries", () => {
    const out = renderToStaticMarkup(
      createElement(CreateTokenForm, { agents: [], busy: false, onCreate: () => {} }),
    );
    for (const p of OFFERED_PERMISSIONS) expect(out).toContain(p.description.replaceAll("'", "&#x27;"));
    expect(out).toContain("At most your own daily cap");
    expect(out).toContain("Confirm risky actions in Zerolag");
    expect(out).toContain("Deploying and other risky actions will wait for you here.");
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
    const form = createElement(CreateTokenForm, { agents: [], busy: false, onCreate: () => {} });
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

describe("build and risky confirmation", () => {
  it("sends confirm_risky false once unchecked", async () => {
    const { tokenBody } = await import("@/lib/personal-tokens");
    const f = { name: " A ", permissions: ["build" as const], all: true, chosen: [], cap: "5", expiry: "30" as const, date: "" };
    expect(tokenBody({ ...f, confirmRisky: false })).toMatchObject({ name: "A", confirm_risky: false, all_agents: true, daily_cap_usd: "5.00" });
    expect(tokenBody({ ...f, confirmRisky: true }).confirm_risky).toBe(true);
  });
  it("offers build and a confirmation checkbox that is on by default", () => {
    expect(OFFERED_PERMISSIONS.map((o) => o.value)).toContain("build");
    const out = renderToStaticMarkup(createElement(CreateTokenForm, { agents: [], busy: false, onCreate: () => {} }));
    expect(out).toContain("Build — start agents, talk to their builder, approve plans, run tests and improvements. Risky and live changes wait for you.");
    expect(out).toMatch(/aria-describedby="token-risky-d" checked=""/);
    expect(out).not.toContain("will happen without asking you");
  });
});

describe("approve, deploy and admin", () => {
  const words = {
    approve:
      "Approve in your app — answer this AI employee's approvals from the app that started the task. Paying, deleting and new kinds of actions still come here.",
    deploy: "Deploy — deploy, take offline, pause and resume. Deploying waits for you.",
    admin: "Admin — ask to connect apps and change autonomy. Connections always wait for you.",
  };
  it("offers the three with their descriptions", () => {
    const out = renderToStaticMarkup(createElement(CreateTokenForm, { agents: [], busy: false, onCreate: () => {} }));
    for (const [value, text] of Object.entries(words)) {
      expect(OFFERED_PERMISSIONS.find((p) => p.value === value)?.description).toBe(text);
      expect(out).toContain(text.replace("employee's", "employee&#x27;s"));
    }
  });
  it("approve needs use, and all three need a reach", () => {
    const f = { name: "App", permissions: [] as Permission[], all: false, chosen: [] as string[], cap: "10.00", expiry: "90" as const, date: "" };
    expect(canCreate({ ...f, permissions: ["approve"], all: true })).toBe(false);
    expect(canCreate({ ...f, permissions: ["use", "approve"], all: true })).toBe(true);
    expect(canCreate({ ...f, permissions: ["deploy"] })).toBe(false);
    expect(canCreate({ ...f, permissions: ["admin"] })).toBe(false);
    expect(canCreate({ ...f, permissions: ["deploy"], chosen: ["a1"] })).toBe(true);
    expect(canCreate({ ...f, permissions: ["admin"], all: true })).toBe(true);
  });
  it("names them in a row", () => {
    expect(permissionWords(["admin", "use", "approve", "deploy"])).toBe("Use, Approve in your app, Deploy, Admin");
  });
  it("a use token's row says which token asked for it", () => {
    const out = renderToStaticMarkup(
      createElement(TokenList, {
        tokens: [token({ requested_by: "Claude Code", name: "Billing app", permissions: ["use"] }), token({ id: "ptk2", name: "Mine" })],
        names: {},
        busy: false,
        onRevoke: () => {},
      }),
    );
    expect(out).toContain("Requested by Claude Code");
    expect(out.split("Requested by").length).toBe(2);
  });
});

describe("an approval answered in an app", () => {
  it("the card says which app answered it", async () => {
    const { DecidedVia } = await import("@/components/studio/approvals/approval-card");
    const { decidedViaLine } = await import("@/lib/approvals");
    expect(decidedViaLine({ status: "done", decided_via: "Billing app · Priya" })).toBe("Approved in Billing app · Priya");
    expect(decidedViaLine({ status: "partly_approved", decided_via: "Billing app · Priya" })).toBe("Approved in Billing app · Priya");
    expect(decidedViaLine({ status: "rejected", decided_via: "Billing app · Priya" })).toBe("Declined in Billing app · Priya");
    expect(decidedViaLine({ status: "approved", decided_via: null })).toBeNull();
    const out = renderToStaticMarkup(createElement(DecidedVia, { approval: { status: "approved", decided_via: "<b>App</b> · Priya" } }));
    expect(out).toContain("Approved in &lt;b&gt;App&lt;/b&gt; · Priya");
    expect(renderToStaticMarkup(createElement(DecidedVia, { approval: { status: "approved", decided_via: null } }))).toBe("");
  });
  it("Home's feed says it too", async () => {
    const { feedText } = await import("@/lib/home");
    const base = { agent_name: "Support", title: null };
    expect(feedText({ ...base, kind: "approval_approved", decided_via: "Billing app · Priya" })).toBe(
      "Support's request was approved in Billing app · Priya.",
    );
    expect(feedText({ ...base, kind: "approval_rejected", decided_via: "Billing app · Priya" })).toBe(
      "Support's request was declined in Billing app · Priya.",
    );
    expect(feedText({ ...base, kind: "approval_approved", decided_via: null })).toBe("You approved Support's request.");
  });
});
