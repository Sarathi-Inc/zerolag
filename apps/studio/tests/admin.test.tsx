import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiError } from "@/lib/api";
import { authMessage } from "@/lib/data/auth";
import { addInvite, listInvites, listUsers, removeInvite, updateUser, type AdminInvite, type AdminUser } from "@/lib/data/admin";
import { InvitesTable } from "@/components/studio/admin/invites-section";
import { UsersTable, disableQuestion, disableUser, parseCap } from "@/components/studio/admin/users-section";

const user = (over: Partial<AdminUser> = {}): AdminUser => ({
  id: "usr_1",
  email: "ana@example.com",
  created_at: "2026-12-01T00:00:00Z",
  is_admin: false,
  is_founding_admin: false,
  disabled: false,
  daily_cap_usd: "20.00",
  daily_cap_is_default: true,
  monthly_cap_usd: "300.00",
  monthly_cap_is_default: true,
  spent_today_usd: "1.50",
  spent_month_usd: "12.00",
  ...over,
});

const mockFetch = (body: unknown, status = 200) => {
  const f = vi.fn(async () => new Response(status === 204 ? null : JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", f);
  return f;
};
const call = (f: ReturnType<typeof mockFetch>) => f.mock.calls[0] as unknown as [string, RequestInit];
const noop = () => {};
const props = { onToggleAdmin: noop, onEditLimits: noop, onDisable: noop, onEnable: noop };

afterEach(() => vi.unstubAllGlobals());

describe("admin data", () => {
  it("adds an invite and lists them", async () => {
    const inv: AdminInvite = { email: "new@example.com", invited_at: "2026-12-15T00:00:00Z", invited_by: null, signed_up: false };
    let f = mockFetch(inv, 201);
    expect(await addInvite("new@example.com")).toEqual(inv);
    expect(call(f)[0]).toBe("/api/admin/invites");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ email: "new@example.com" });
    f = mockFetch({ invites: [inv] });
    expect(await listInvites()).toEqual([inv]);
    f = mockFetch({ users: [user()] });
    expect((await listUsers())[0].email).toBe("ana@example.com");
    f = mockFetch(null, 204);
    await removeInvite("a+b@example.com");
    expect(call(f)[0]).toBe("/api/admin/invites/a%2Bb%40example.com");
  });

  it("patches a user", async () => {
    const f = mockFetch(user({ disabled: true }));
    await updateUser("usr_1", { disabled: true });
    expect(call(f)[0]).toBe("/api/admin/users/usr_1");
    expect(call(f)[1].method).toBe("PATCH");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ disabled: true });
  });
});

describe("Invites", () => {
  it("shows a new invite as not yet signed up", () => {
    const html = renderToStaticMarkup(
      createElement(InvitesTable, {
        invites: [
          { email: "new@example.com", invited_at: "2026-12-15T00:00:00Z", invited_by: "boss@example.com", signed_up: false },
          { email: "old@example.com", invited_at: "2026-12-01T00:00:00Z", invited_by: null, signed_up: true },
        ],
        onRemove: noop,
      }),
    );
    expect(html).toContain("new@example.com");
    expect(html).toContain("not yet");
    expect(html).toContain("signed up");
    expect(html).toContain("Remove");
  });
});

describe("Users", () => {
  it("hides limit editing from promoted admins", () => {
    const html = renderToStaticMarkup(createElement(UsersTable, { users: [user()], isFounder: false, ...props }));
    expect(html).not.toContain("Edit limits");
    expect(html).toContain("$1.50");
    expect(html).toContain("$20.00");
  });

  it("lets the founder edit limits", () => {
    const html = renderToStaticMarkup(createElement(UsersTable, { users: [user()], isFounder: true, ...props }));
    expect(html).toContain("Edit limits");
  });

  it("shows Founder and no Disable for founding admins", () => {
    const html = renderToStaticMarkup(
      createElement(UsersTable, { users: [user({ is_admin: true, is_founding_admin: true })], isFounder: true, ...props }),
    );
    expect(html).toContain("Founder");
    expect(html).not.toContain("Disable");
  });

  it("shows a dash when there is no monthly cap, and Disabled accounts offer Enable", () => {
    const html = renderToStaticMarkup(
      createElement(UsersTable, { users: [user({ monthly_cap_usd: null, disabled: true })], isFounder: false, ...props }),
    );
    expect(html).toContain("—");
    expect(html).toContain("Disabled");
    expect(html).toContain("Enable");
  });

  it("offers no Admin switch or Disable on your own row", () => {
    const html = renderToStaticMarkup(
      createElement(UsersTable, { users: [user({ is_admin: true })], isFounder: false, meId: "usr_1", ...props }),
    );
    expect(html).toContain("You");
    expect(html).not.toContain("Disable");
    expect(html).not.toContain("switch");
  });

  it("asks before disabling and then calls updateUser({disabled: true})", async () => {
    expect(disableQuestion(user())).toContain("ana@example.com");
    const update = vi.fn(async () => user({ disabled: true }));
    await disableUser(user(), update);
    expect(update).toHaveBeenCalledWith("usr_1", { disabled: true });
  });

  it("validates limits before sending", () => {
    expect(parseCap("")).toEqual({ ok: true, value: null });
    expect(parseCap(" 25.5 ")).toEqual({ ok: true, value: 25.5 });
    expect(parseCap("0")).toEqual({ ok: true, value: 0 });
    expect(parseCap("10000")).toEqual({ ok: true, value: 10000 });
    for (const bad of ["-1", "10000.01", "abc", "1.234", "1e3"]) {
      const r = parseCap(bad);
      expect(r.ok).toBe(false);
    }
  });
});

describe("Sign-in message", () => {
  it("shows the disabled sentence as is", () => {
    const s = "This account is disabled. Contact admin@example.com.";
    expect(authMessage(new ApiError(403, s))).toBe(s);
  });
  it("still says invitation only for sign-up", () => {
    expect(authMessage(new ApiError(403, "Sign-up is by invitation only."))).toBe("Sign-up is by invitation only.");
  });
});
