import type { NextConfig } from "next";

// The app only ever calls relative /api/* URLs; Next forwards them to the
// Zerolag API so the session cookie stays same-origin. API_URL is read when
// the server starts (dev) or builds (Docker build arg).
const API_URL = process.env.API_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  devIndicators: false,
  output: "standalone",
  // A builder turn runs inside its request and can take well over Next's default 30 s
  // proxy timeout; past that the browser got an error while the turn carried on.
  experimental: { proxyTimeout: 180_000 },
  // Old addresses keep working: Connections moved from /integrations (the query, such as an
  // OAuth return's ?connected=gmail, carries over), Templates became New agent's start, and the
  // Assistant became Delegate (memory items and bookmarks link to its tasks).
  async redirects() {
    return [
      { source: "/integrations/:path*", destination: "/connections/:path*", permanent: false },
      { source: "/templates", destination: "/agents/new", permanent: false },
      { source: "/assistant", destination: "/delegate", permanent: false },
      { source: "/assistant/:thread", destination: "/delegate/:thread", permanent: false },
    ];
  },
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/api/:path*` }];
  },
};

export default nextConfig;
