import type { NextConfig } from "next";

// The app only ever calls relative /api/* URLs; Next forwards them to the
// Zerolag API so the session cookie stays same-origin. API_URL is read when
// the server starts (dev) or builds (Docker build arg).
const API_URL = process.env.API_URL ?? "http://localhost:8000";
// e2e only (playwright.config.ts, under `next dev`): a second API whose Assistant (Delegate)
// jobs can run, for browsers that carry the `zl-e2e-api=delegate` cookie. Unset everywhere
// else, and ignored in a production build or server even if it is set.
function e2eDelegateApiUrl(): string | undefined {
  const url = process.env.E2E_DELEGATE_API_URL;
  return url && process.env.NODE_ENV !== "production" ? url : undefined;
}

const nextConfig: NextConfig = {
  devIndicators: false,
  output: "standalone",
  // A builder turn runs inside its request and can take well over Next's default 30 s
  // proxy timeout; past that the browser got an error while the turn carried on.
  experimental: { proxyTimeout: 180_000 },
  // Old addresses keep working: Connections moved from /integrations (the query, such as an
  // OAuth return's ?connected=gmail, carries over), Templates became New agent's start, and the
  // Assistant became Delegate (memory items and bookmarks link to its tasks), and the Browser
  // page went: its logins are in Connections, its runs show in the task or employee that ran them.
  async redirects() {
    return [
      { source: "/integrations/:path*", destination: "/connections/:path*", permanent: false },
      { source: "/templates", destination: "/agents/new", permanent: false },
      { source: "/assistant", destination: "/delegate", permanent: false },
      { source: "/assistant/:thread", destination: "/delegate/:thread", permanent: false },
      { source: "/browser", destination: "/connections", permanent: false },
    ];
  },
  async rewrites() {
    const E2E_DELEGATE_API_URL = e2eDelegateApiUrl();
    return [
      ...(E2E_DELEGATE_API_URL
        ? [
            {
              source: "/api/:path*",
              has: [{ type: "cookie" as const, key: "zl-e2e-api", value: "delegate" }],
              destination: `${E2E_DELEGATE_API_URL}/api/:path*`,
            },
          ]
        : []),
      { source: "/api/:path*", destination: `${API_URL}/api/:path*` },
    ];
  },
};

export default nextConfig;
