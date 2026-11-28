// Real projects made through the API (the scripted Anthropic mock answers), for the usage,
// activity and versions specs.
import { expect, type APIRequestContext, type Page } from "@playwright/test";

export const SUPPORT_PROMPT = "Build a customer support agent that answers questions about orders and returns.";
export const API = "http://localhost:8100";

const mark = () => `[zl:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}:]`;

/** A support plan (v1), or v1 then a more formal v2 when `formal`; not approved yet. */
export async function plannedProject(page: Page, opts: { formal?: boolean } = {}) {
  const created = await page.request.post("/api/projects", { data: { prompt: `${SUPPORT_PROMPT} ${mark()}` } });
  expect(created.status()).toBe(201);
  const { id } = await created.json();
  const planned = await page.request.post(`/api/projects/${id}/messages`, { data: { text: "Friendly" } });
  expect((await planned.json()).status).toBe("prd");
  if (opts.formal) {
    const changed = await page.request.post(`/api/projects/${id}/messages`, { data: { text: "Make it more formal" } });
    expect((await changed.json()).status).toBe("prd");
  }
  return id as string;
}

/** Approved and built until Ready. */
export async function builtProject(page: Page, opts: { formal?: boolean } = {}) {
  const id = await plannedProject(page, opts);
  expect((await page.request.post(`/api/projects/${id}/approve`, { data: {} })).status()).toBe(200);
  await expect
    .poll(async () => (await (await page.request.get(`/api/projects/${id}`)).json()).status, { timeout: 30_000 })
    .toBe("ready");
  return id;
}

/** Deployed (in-process in e2e) and running: its REST address and the key shown once. */
export async function deployedProject(page: Page) {
  const id = await builtProject(page);
  const res = await page.request.post(`/api/projects/${id}/deploy`, { data: {} });
  expect(res.status()).toBe(200);
  const { apiKey } = await res.json();
  expect(apiKey).toMatch(/^zla_/);
  await expect
    .poll(async () => (await (await page.request.get(`/api/projects/${id}/deployment`)).json()).status, { timeout: 30_000 })
    .toBe("running");
  const { endpoints } = await (await page.request.get(`/api/projects/${id}/deployment`)).json();
  return { id, key: apiKey as string, rest: endpoints.rest as string };
}

/** A caller outside Zerolag (no cookies) sends one REST run. */
export async function callAgent(outside: APIRequestContext, rest: string, key: string, input: string) {
  const res = await outside.post(rest, { headers: { Authorization: `Bearer ${key}` }, data: { input } });
  expect(res.status()).toBe(200);
  return res.json();
}
