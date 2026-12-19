import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: unknown }) =>
    createElement("a", { href, ...rest }, children as never),
}));
vi.mock("next/navigation", () => ({
  usePathname: () => "/docs",
  useRouter: () => ({ push: () => {}, replace: () => {} }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("sonner", () => ({ toast: () => {} }));

import DocsLayout from "@/app/docs/layout";
import DocsHome from "@/app/docs/page";
import ApiPage from "@/app/docs/api/page";
import SkillsPage from "@/app/docs/skills/page";
import SecurityPage from "@/app/docs/security/page";
import { ApiReferenceView } from "@/components/docs/api-reference";
import { SkillsView } from "@/components/docs/skills-list";
import { QUICK_PERMISSIONS, QuickStartView, envLines, firstMessage } from "@/components/docs/quick-start";
import { SecurityView } from "@/components/docs/security";
import {
  REFERENCE_ERROR,
  REFERENCE_PATH,
  SETTINGS_CHECKLIST,
  callsByPermission,
  confirmWords,
  copyLink,
  getReference,
  permissionWords,
  type Reference,
} from "@/lib/docs";

const sample: Reference = {
  api_base: "https://api.example.test",
  mcp_url: "https://api.example.test/mcp",
  studio: "https://studio.example.test",
  permissions: [
    { name: "read", description: "Read — see agents.", implies: [], requires: [] },
    { name: "build", description: "Build — start agents.", implies: ["read"], requires: [] },
    { name: "use", description: "Use — give AI employees tasks.", implies: [], requires: [] },
    { name: "approve", description: "Approve in your app.", implies: [], requires: ["use"] },
  ],
  calls: [
    {
      name: "me",
      method: "GET",
      path: "/v1/me",
      permission: "any",
      summary: "Who this token is.",
      request: null,
      confirm: "never",
      confirm_note: null,
    },
    {
      name: "approve_plan",
      method: "POST",
      path: "/v1/agents/{agent_id}/plan/approve",
      permission: "build",
      summary: "Approve the agent's plan.",
      request: { version: "The plan version you saw." },
      confirm: "when_confirmations_on",
      confirm_note: "Only a plan not yet approved that is an AI employee's or adds risky abilities.",
    },
    {
      name: "request_connection",
      method: "POST",
      path: "/v1/connections",
      permission: "admin",
      summary: "Ask to connect an app.",
      request: { app: "The app to connect." },
      confirm: "always",
      confirm_note: null,
    },
    {
      name: "get_task",
      method: "GET",
      path: "/v1/tasks/{task_id}",
      permission: ["use", "delegate"],
      summary: "One task.",
      request: null,
      confirm: "never",
      confirm_note: null,
    },
  ],
  mcp_tools: [
    { name: "list_employees", permission: "use" },
    { name: "get_task", permission: ["use", "delegate"] },
    { name: "ask_delegate", permission: "delegate" },
  ],
  skills: [
    {
      name: "zerolag-build",
      version: "1.0.0",
      title: "Build an agent with Zerolag",
      summary: "Use when the person asks you to build an agent.",
      url: "https://api.example.test/skills/zerolag-build/SKILL.md",
    },
    {
      name: "zerolag-connect",
      version: "1.0.0",
      title: "Connect company systems to Zerolag",
      summary: "Use when an agent needs a company app.",
      url: "https://api.example.test/skills/zerolag-connect/SKILL.md",
    },
  ],
};

// React escapes apostrophes and quotes; the assertions compare plain text.
const html = (el: Parameters<typeof renderToStaticMarkup>[0]) =>
  renderToStaticMarkup(el).replaceAll("&#x27;", "'").replaceAll("&quot;", '"');
const headings = (out: string) => [...out.matchAll(/<h[12][^>]*>(.*?)<\/h[12]>/g)].map((m) => m[1].replace(/<[^>]+>/g, ""));

afterEach(() => vi.unstubAllGlobals());

describe("docs pages render signed out", () => {
  it("the layout has the public header: Zerolag, Docs, API, Skills, Security, Sign in", () => {
    const out = html(createElement(DocsLayout, null, createElement("p", null, "body")));
    for (const href of ["/", "/docs", "/docs/api", "/docs/skills", "/docs/security", "/sign-in"]) {
      expect(out).toContain(`href="${href}"`);
    }
    expect(out).toContain("Zerolag");
    expect(out).toContain("body");
  });

  it("/docs explains Zerolag and the four steps", () => {
    const out = html(createElement(DocsHome));
    const h = headings(out);
    expect(h).toContain("Build AI employees from your own AI tool");
    expect(h).toContain("How building works");
    expect(h).toContain("Start in four steps");
    expect(out).toContain("ZEROLAG_TOKEN");
    expect(out).toContain("ZEROLAG_API");
    expect(h).toContain("Quick start");
    expect(out).toContain('href="/settings/personal-access"');
    expect(out).toContain('href="/docs/skills"');
    expect(out).toContain('href="/docs/api"'); // where the API address is shown
    expect(out.match(/<li/g)?.length).toBeGreaterThanOrEqual(4);
  });

  it("/docs/api, /docs/skills and /docs/security show their headings while the reference loads", () => {
    expect(headings(html(createElement(ApiPage)))).toContain("API and MCP reference");
    expect(headings(html(createElement(SkillsPage)))).toContain("Skills for your AI tool");
    const sec = html(createElement(SecurityPage));
    expect(headings(sec)).toContain("Security");
    // The checklist doesn't wait for the reference.
    expect(sec).toContain("Settings checklist");
  });
});

describe("the API page", () => {
  it("renders the permissions, every call, the badges with their notes, request fields and MCP", () => {
    const out = html(createElement(ApiReferenceView, { reference: sample }));
    for (const p of sample.permissions) expect(out).toContain(p.description);
    expect(out).toContain("Needs use");
    for (const c of sample.calls) {
      expect(out).toContain(c.path);
      expect(out).toContain(c.summary);
    }
    expect(out.match(/data-call=/g)?.length).toBe(sample.calls.length);
    expect(out).toContain("Waits for you when Confirm risky actions is on");
    expect(out).toContain(sample.calls[1].confirm_note);
    expect(out).toContain(">Waits for you<");
    expect(out).toContain("version");
    expect(out).toContain("The plan version you saw.");
    expect(out).toContain("<details");
    expect(out).toContain("https://api.example.test/mcp");
    for (const t of sample.mcp_tools) expect(out).toContain(t.name);
    expect(out).toContain("use or delegate");
  });

  it("groups calls by permission, any token first", () => {
    const groups = callsByPermission(sample.calls);
    expect(groups.map((g) => g.label)).toEqual(["Any token", "build", "admin", "use or delegate"]);
    expect(groups[1].calls.map((c) => c.name)).toEqual(["approve_plan"]);
  });

  it("words the permission and the confirmation", () => {
    expect(permissionWords("any")).toBe("Any token");
    expect(permissionWords(["use", "delegate"])).toBe("use or delegate");
    expect(confirmWords("always")).toBe("Waits for you");
    expect(confirmWords("when_confirmations_on")).toBe("Waits for you when Confirm risky actions is on");
    expect(confirmWords("never")).toBeNull();
  });
});

describe("the Skills page", () => {
  it("shows each skill with its version, URL and a Copy link button, and the other skills note", () => {
    const out = html(createElement(SkillsView, { skills: sample.skills }));
    for (const s of sample.skills) {
      expect(out).toContain(s.title);
      expect(out).toContain(s.summary);
      expect(out).toContain(s.url);
      expect(out).toContain(`Version ${s.version}`);
    }
    expect(out.match(/Copy link/g)?.length).toBe(sample.skills.length);
    expect(out).toContain("What it does");
    expect(out).toContain('href="/skills"');
  });

  it("Copy link copies the exact URL", async () => {
    const writeText = vi.fn(async () => {});
    const url = sample.skills[0].url;
    expect(await copyLink(url, { writeText })).toBe(true);
    expect(writeText).toHaveBeenCalledWith(url);
    const broken = vi.fn(async () => {
      throw new Error("denied");
    });
    expect(await copyLink(url, { writeText: broken })).toBe(false);
  });
});

describe("the Security page", () => {
  it("states the facts and carries the settings checklist", () => {
    const out = html(createElement(SecurityView, { reference: sample, error: null }));
    for (const h of [
      "Permissions",
      "What waits for you",
      "Spending caps",
      "Secrets",
      "Private networks",
      "Untrusted text",
      "Audit log",
      "Revoking a token",
      "Approvals in your app",
      "Settings checklist",
    ]) {
      expect(headings(out)).toContain(h);
    }
    for (const item of SETTINGS_CHECKLIST) expect(out).toContain(item.label);
    expect(SETTINGS_CHECKLIST.map((i) => i.label)).toEqual([
      "Token permissions",
      "Reach",
      "Expiry",
      "Spending cap",
      "Confirmations",
      "Apps and actions",
      "Autonomy",
      "Connections",
      "Deploy state",
    ]);
    // What waits for you comes from the reference.
    expect(out).toContain("/v1/connections");
    expect(out).toContain("/v1/agents/{agent_id}/plan/approve");
    expect(out).toContain("Approve the agent's plan."); // each call's summary
    expect(out).toContain("App keys and passwords never pass through a token.");
    expect(out).toContain("counts on your cap only"); // an approved request's work is the owner's
    expect(out).not.toContain("/v1/me<");
    expect(out).toContain("90 days");
    expect(out).toContain('href="/connections"');
  });

  it("shows a plain sentence when the reference can't load", () => {
    const out = html(createElement(SecurityView, { reference: null, error: REFERENCE_ERROR }));
    expect(out.split(REFERENCE_ERROR).length - 1).toBe(1); // said once, not in each part
    expect(out).toContain("Settings checklist");
  });
});

describe("no page calls a signed-in endpoint", () => {
  it("getReference fetches only the public reference, without the session", async () => {
    const fn = vi.fn(async () => new Response(JSON.stringify(sample), { status: 200 }));
    vi.stubGlobal("fetch", fn);
    expect(await getReference()).toEqual(sample);
    expect(fn).toHaveBeenCalledTimes(1);
    const [url, init] = fn.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(REFERENCE_PATH);
    expect(REFERENCE_PATH).toBe("/api/docs/reference");
    expect(init.credentials).toBe("omit");
  });

  it("getReference throws the plain sentence on a failure", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("nope", { status: 500 })));
    await expect(getReference()).rejects.toThrow(REFERENCE_ERROR);
  });

  it("no docs source names another /api path, the session guard or the signed-in data helpers", () => {
    const root = path.resolve(__dirname, "..");
    const files: string[] = [];
    const walk = (dir: string) => {
      for (const name of readdirSync(dir)) {
        const p = path.join(dir, name);
        if (statSync(p).isDirectory()) walk(p);
        else if (/\.tsx?$/.test(name)) files.push(p);
      }
    };
    walk(path.join(root, "app/docs"));
    walk(path.join(root, "components/docs"));
    files.push(path.join(root, "lib/docs.ts"));
    expect(files.length).toBeGreaterThanOrEqual(8);
    for (const f of files) {
      const src = readFileSync(f, "utf-8");
      const apis = [...src.matchAll(/["'`](\/api\/[^"'`]*)/g)].map((m) => m[1]);
      expect(apis.every((a) => a === "/api/docs/reference"), f).toBe(true);
      expect(src, f).not.toMatch(/SessionGuard|@\/lib\/api|@\/lib\/data|@\/lib\/store/);
    }
  });
});

describe("links to the docs", () => {
  it("the landing page's nav and footer link to /docs", async () => {
    const { SiteNav } = await import("@/components/landing/site-nav");
    const { SiteFooter } = await import("@/components/landing/site-footer");
    expect(html(createElement(SiteNav))).toContain('href="/docs"');
    expect(html(createElement(SiteFooter))).toContain('href="/docs"');
  });

  it("the Settings token page links to /docs and /docs/skills", async () => {
    const { default: Page } = await import("@/app/(studio)/settings/personal-access/page");
    const out = html(createElement(Page));
    expect(out).toContain('href="/docs"');
    expect(out).toContain('href="/docs/skills"');
  });
});

describe("quick start", () => {
  const api = "https://api.example.test";
  const urls = [`${api}/skills/zerolag-build/SKILL.md`, `${api}/skills/zerolag-company-setup/SKILL.md`];

  it("sets both variables from this Zerolag's API address, with a placeholder token", () => {
    const env = envLines(api);
    expect(env).toContain(`export ZEROLAG_API=${api}`);
    expect(env).toContain("export ZEROLAG_TOKEN=zlp_…");
    expect(env).not.toMatch(/zlp_[A-Za-z0-9]/);
  });

  it("the first message names both variables and every skill link", () => {
    const msg = firstMessage(urls);
    expect(msg).toContain("$ZEROLAG_API");
    expect(msg).toContain("$ZEROLAG_TOKEN");
    for (const u of urls) expect(msg).toContain(u);
  });

  it("renders the permissions to pick, both blocks and copy buttons", () => {
    const out = renderToStaticMarkup(createElement(QuickStartView, { apiBase: api, skillUrls: urls }));
    for (const p of QUICK_PERMISSIONS) expect(out).toContain(`>${p}<`);
    expect(out).toContain(">approve<");
    expect(out).toContain('aria-label="Environment"');
    expect(out).toContain('aria-label="First message"');
    expect(out).toContain('aria-label="Copy environment"');
    expect(out).toContain('aria-label="Copy first message"');
    expect(out).toContain(urls[1]);
  });
});
