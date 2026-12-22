import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  listOrganisations,
  makeOrganisationAdmin,
  updateOrganisation,
  type AdminOrganisation,
} from "@/lib/data/admin";
import { OrganisationsLoadError, OrganisationsTable, loadOrganisations, parseTotal, spendLine } from "@/components/studio/admin/organisations-section";

const org = (over: Partial<AdminOrganisation> = {}): AdminOrganisation => ({
  id: "org_1",
  name: "Acme",
  members: 2,
  admins: ["ana@example.com"],
  no_working_admin: false,
  enabled_members: [],
  daily_cap_usd: null,
  monthly_cap_usd: "300.00",
  spent_today: "3.75",
  spent_this_month: "40.00",
  ...over,
});

const mockFetch = (body: unknown, status = 200) => {
  const f = vi.fn(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", f);
  return f;
};
const call = (f: ReturnType<typeof mockFetch>) => f.mock.calls[0] as unknown as [string, RequestInit];
const noop = () => {};
const render = (o: AdminOrganisation, isFounder = true) =>
  renderToStaticMarkup(createElement(OrganisationsTable, { organisations: [o], isFounder, onEditTotals: noop, onMakeAdmin: noop }));

afterEach(() => vi.unstubAllGlobals());

describe("parseTotal", () => {
  it("blank is no limit; amounts stay exact text", () => {
    expect(parseTotal("  ")).toEqual({ ok: true, value: null });
    expect(parseTotal(" 12.5 ")).toEqual({ ok: true, value: "12.5" });
    expect(parseTotal("0")).toEqual({ ok: true, value: "0" });
    expect(parseTotal("100000")).toEqual({ ok: true, value: "100000" });
  });
  it("refuses bad amounts", () => {
    for (const bad of ["-1", "1.234", "abc", "100000.01", "1e3"]) expect(parseTotal(bad).ok).toBe(false);
  });
});

describe("organisations table", () => {
  it("shows spend against totals, and No limit for a blank one", () => {
    expect(spendLine("3.75", null)).toBe("$3.75 · No limit");
    expect(spendLine("40", "300.00")).toBe("$40.00 of $300.00");
    const html = render(org());
    expect(html).toContain("Acme");
    expect(html).toContain("2 members");
    expect(html).toContain("ana@example.com");
    expect(html).toContain("Today $3.75 · No limit");
    expect(html).toContain("Month $40.00 of $300.00");
    expect(html).toContain("Edit totals");
    expect(html).not.toContain("No working admin");
  });
  it("hides Edit totals from a non-founding admin", () => {
    expect(render(org(), false)).not.toContain("Edit totals");
  });
  it("flags no working admin with a Make admin picker", () => {
    const html = render(org({ no_working_admin: true, enabled_members: [{ id: "usr_2", email: "bo@example.com" }] }));
    expect(html).toContain("No working admin");
    expect(html).toContain("Make admin");
    expect(html).toContain("bo@example.com");
  });
});

describe("organisations data", () => {
  it("lists, patches and makes an admin", async () => {
    let f = mockFetch({ organisations: [org()] });
    expect((await listOrganisations())[0].name).toBe("Acme");
    expect(call(f)[0]).toBe("/api/admin/organisations");
    f = mockFetch(org());
    await updateOrganisation("org_1", { daily_cap_usd: null, monthly_cap_usd: "300" });
    expect(call(f)[0]).toBe("/api/admin/organisations/org_1");
    expect(call(f)[1].method).toBe("PATCH");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ daily_cap_usd: null, monthly_cap_usd: "300" });
    f = mockFetch(org());
    await makeOrganisationAdmin("org_1", "usr_2");
    expect(call(f)[0]).toBe("/api/admin/organisations/org_1/admins");
    expect(call(f)[1].method).toBe("POST");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ user_id: "usr_2" });
  });
});

describe("organisations load on their own", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("a failing list is an error for that section only; a good one is the list", async () => {
    mockFetch({ detail: "Organisations can't be listed right now." }, 400);
    expect(await loadOrganisations()).toEqual({ error: "Organisations can't be listed right now." });
    mockFetch({ organisations: [org()] });
    expect(await loadOrganisations()).toEqual({ organisations: [org()] });
  });

  it("the section's error shows the sentence and a Retry", () => {
    const h = renderToStaticMarkup(createElement(OrganisationsLoadError, { message: "No luck.", onRetry: () => {} }));
    expect(h).toContain("No luck.");
    expect(h).toContain(">Retry<");
    expect(h).toContain('role="alert"');
  });
});
