import { test, expect, expectNoA11yViolations, uniqueEmail, PASSWORD } from "./fixtures";
import type { BrowserContext } from "@playwright/test";

type StorageState = Awaited<ReturnType<BrowserContext["storageState"]>>;

/** Stands in for the real project's id in route names; filled in once beforeAll has made it. */
const PROJECT = "/agents/new/<project>";
/** A real agent built by the mock (its overview and real tabs). */
const BUILT = "/agents/<built>";
const BUILT_TEST = "/agents/<built>/test";
const BUILT_ACTIVITY = "/agents/<built>/activity";
const BUILT_VERSIONS = "/agents/<built>/versions";

const TABS = [
  "",
  "/test",
  "/knowledge",
  "/tools",
  "/browser",
  "/skills",
  "/memory",
  "/schedule",
  "/activity",
  "/versions",
  "/changes",
  "/feedback",
  "/deploy",
];

const ROUTES: string[] = [
  "/",
  "/home",
  "/sign-in",
  "/sign-up",
  "/onboarding",
  "/agents",
  "/agents/new",
  "/templates",
  "/integrations",
  "/usage",
  "/settings",
  "/kit",
  PROJECT,
  BUILT,
  BUILT_TEST,
  BUILT_ACTIVITY,
  BUILT_VERSIONS,
  // Sample agent pages stay for the UI kit (nothing links to them); one agent covers every tab.
  ...TABS.map((t) => `/agents/customer-support-agent${t}`),
];

// One account per worker, signed up once, with one real project that has a plan
// (made through the scripted Anthropic mock). Every sweep test reuses its session.
let session: StorageState;
let projectPath: string;
let builtId: string;

test.use({ signedIn: false, storageState: async ({}, provide) => provide(session) });

test.beforeAll(async ({ browser }) => {
  const ctx = await browser.newContext({ baseURL: "http://localhost:3100" });
  const signup = await ctx.request.post("/api/auth/signup", {
    data: { email: uniqueEmail("sweep"), password: PASSWORD },
  });
  expect(signup.status()).toBe(201);
  const created = await ctx.request.post("/api/projects", {
    data: { prompt: "Build a customer support agent that answers questions about orders and returns." },
  });
  expect(created.status()).toBe(201);
  const { id } = await created.json();
  const planned = await ctx.request.post(`/api/projects/${id}/messages`, { data: { text: "Friendly" } });
  expect((await planned.json()).status).toBe("prd");
  projectPath = `/agents/new/${id}`;
  const second = await ctx.request.post("/api/projects", {
    data: { prompt: "Build a customer support agent that answers questions about orders and returns." },
  });
  builtId = (await second.json()).id;
  await ctx.request.post(`/api/projects/${builtId}/messages`, { data: { text: "Friendly" } });
  expect((await ctx.request.post(`/api/projects/${builtId}/approve`, { data: {} })).status()).toBe(200);
  await expect
    .poll(async () => (await (await ctx.request.get(`/api/projects/${builtId}`)).json()).status, { timeout: 30_000 })
    .toBe("ready");
  session = await ctx.storageState();
  await ctx.close();
});

const slug = (route: string) =>
  route === "/"
    ? "landing"
    : route === PROJECT
      ? "agents-new-project"
      : route.slice(1).replace(/[<>]/g, "").replace(/\//g, "-");
const target = (route: string) =>
  route === PROJECT ? projectPath : route.startsWith("/agents/<built>") ? route.replace("<built>", builtId) : route;

for (const theme of ["light", "dark"] as const) {
  for (const route of ROUTES) {
    test(`sweep ${route} (${theme})`, async ({ page }, info) => {
      await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
      await page.goto(target(route));
      if (route === "/agents/new") await page.waitForURL(/\/agents\/new\/[^/]+$/);
      if (route === PROJECT) {
        await expect(page.getByTestId("prd-panel")).toBeVisible();
        // entrance animations done, so contrast is measured on final colours
        await page.waitForFunction(() => document.getAnimations().every((a) => a.playState !== "running"));
      }
      await expect(page.locator("h1").first()).toBeVisible();
      await expect(page.locator("html")).toHaveClass(new RegExp(`\\b${theme}\\b`));

      const overflow = await page.evaluate(() => {
        const el = document.scrollingElement!;
        return el.scrollWidth - el.clientWidth;
      });
      expect(overflow, "no horizontal scroll").toBeLessThanOrEqual(0);

      await expectNoA11yViolations(page);

      await page.screenshot({
        path: `screens/${slug(route)}-${info.project.name}-${theme}.png`,
        fullPage: true,
      });
    });
  }
}
