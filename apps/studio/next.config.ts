import type { NextConfig } from "next";

// The app only ever calls relative /api/* URLs; Next forwards them to the
// Zerolag API so the session cookie stays same-origin. API_URL is read when
// the server starts (dev) or builds (Docker build arg).
const API_URL = process.env.API_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  devIndicators: false,
  output: "standalone",
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/api/:path*` }];
  },
};

export default nextConfig;
