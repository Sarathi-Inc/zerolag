import { defineConfig, devices } from "@playwright/test";

const PG = "postgresql+asyncpg://zerolag:zerolag@localhost:5432";
/** Create the API's databases if missing, then migrate the first (each API creates only its own). */
const apiSetup = (dbs: string[]) =>
  `uv run --package zerolag python apps/studio/e2e/ensure-db.py ${dbs.join(" ")} && ` +
  `uv run --package zerolag alembic -c services/zerolag/alembic.ini -x url=${PG}/${dbs[0]} upgrade head`;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: "list",
  use: { baseURL: "http://localhost:3100", trace: "retain-on-failure" },
  projects: [
    {
      name: "desktop",
      grepInvert: /@long-running/,
      use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } },
    },
    {
      name: "tablet",
      grepInvert: /@long-running/,
      use: { ...devices["Desktop Chrome"], viewport: { width: 834, height: 1112 } },
    },
    {
      name: "mobile",
      grepInvert: /@long-running/,
      use: { ...devices["Desktop Chrome"], viewport: { width: 390, height: 844 } },
    },
    // Long-running (task) agents, one at a time on a desktop viewport: the in-process runtime
    // runs one task agent per API process (DBOS is one per process), so a second would stop
    // the first mid-test.
    {
      name: "long-running",
      grep: /@long-running/,
      workers: 1,
      use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } },
    },
  ],
  // Four servers: scripted Anthropic mock (4010), the Zerolag API on its own e2e database
  // (8100; not zerolag_test, which pytest drops and truncates), a second API for Delegate (8101),
  // and Next (3100) rewriting /api/* to the first API, or to the second for a browser carrying the
  // `zl-e2e-api=delegate` cookie (e2e/delegate.spec.ts). The APIs and mock never reuse a running
  // server, so tests cannot reach the Docker `api`.
  webServer: [
    {
      command: "node e2e/mock-anthropic.mjs",
      url: "http://localhost:4010/health",
      reuseExistingServer: false,
    },
    {
      command:
        apiSetup(["zerolag_e2e"]) +
        " && " +
        // keep-alive outlasts Node's (5 s) so the Next proxy never reuses a socket the API is closing (ECONNRESET)
        "uv run --package zerolag uvicorn zerolag.app:create_app --factory --port 8100 --timeout-keep-alive 65",
      cwd: "../..",
      url: "http://localhost:8100/health",
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        ZEROLAG_DATABASE_URL: `${PG}/zerolag_e2e`,
        ZEROLAG_ANTHROPIC_BASE_URL: "http://localhost:4010",
        ANTHROPIC_API_KEY: "test",
        // The Test tab's agents run inside this API process (no Docker in e2e); their
        // model calls come back to its gateway, and on to the mock.
        ZEROLAG_RUNTIME: "inprocess",
        ZEROLAG_AGENT_GATEWAY_URL: "http://localhost:8100/gateway",
        // Deployed agents' public addresses point at this API, so e2e can call what the Deploy tab shows.
        ZEROLAG_PUBLIC_BASE_URL: "http://localhost:8100",
        // Tool agents: the Test tab's agents call this API's tool gateway; web_search goes to the
        // mock's stand-in SearXNG, and never to Tavily (an empty key overrides the repo .env).
        ZEROLAG_AGENT_TOOLS_URL: "http://localhost:8100",
        ZEROLAG_SEARXNG_URL: "http://localhost:4010",
        TAVILY_API_KEY: "",
      },
    },
    {
      // Delegate's jobs need DBOS, which in-process agents hold in the first API, so they run
      // here: its own database (preview and deploy startup reset what that database records),
      // its own DBOS system database (never the dev one), no Docker (a bad DOCKER_HOST: startup
      // never lists or removes a container), a fixed key (jobs keep data encrypted), and no
      // outside services.
      command:
        apiSetup(["zerolag_e2e_delegate", "zerolag_e2e_dbos"]) +
        " && uv run --package zerolag uvicorn zerolag.app:create_app --factory --port 8101 --timeout-keep-alive 65",
      cwd: "../..",
      url: "http://localhost:8101/health",
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        ZEROLAG_DATABASE_URL: `${PG}/zerolag_e2e_delegate`,
        ZEROLAG_DBOS_DATABASE_URL: "postgresql://zerolag:zerolag@localhost:5432/zerolag_e2e_dbos",
        // test-only key for the e2e API, not a secret
        ZEROLAG_SECRET_KEY: "hVTHgNCr2EcMKb3PcKTEupyNxETeOqUXKDTM3KEJUJs=",
        DOCKER_HOST: "unix:///nonexistent/zerolag-e2e-no-docker.sock",
        ZEROLAG_ANTHROPIC_BASE_URL: "http://localhost:4010",
        ANTHROPIC_API_KEY: "test",
        OPENAI_API_KEY: "",
        COMPOSIO_API_KEY: "",
        BROWSERBASE_API_KEY: "",
        BROWSERBASE_PROJECT_ID: "",
        ZEROLAG_AGENT_GATEWAY_URL: "http://localhost:8101/gateway",
        ZEROLAG_PUBLIC_BASE_URL: "http://localhost:8101",
        ZEROLAG_AGENT_TOOLS_URL: "http://localhost:8101",
        ZEROLAG_SEARXNG_URL: "http://localhost:4010",
        TAVILY_API_KEY: "",
      },
    },
    {
      command: "npx next dev -p 3100",
      port: 3100,
      reuseExistingServer: false,
      env: { NEXT_PUBLIC_SAMPLE_DELAY: "0", API_URL: "http://localhost:8100", E2E_DELEGATE_API_URL: "http://localhost:8101" },
    },
  ],
});
