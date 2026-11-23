// The builder UI (ADR 0013 §7, #167). The browser only ever talks to this origin:
// pages from here, and /api/* forwarded unchanged to the gateway, so the gateway needs
// no CORS and the UI holds no logic or data of its own (it calls only the REST API).
const gateway = process.env.GATEWAY_URL ?? "http://127.0.0.1:8480";

/** @type {import('next').NextConfig} */
const config = {
  output: "standalone", // a self-contained server for the container image
  poweredByHeader: false,
  reactStrictMode: true,
  // No image optimization, so no sharp: its libvips is LGPL (licenses.toml, ADR 0006).
  images: { unoptimized: true },
  // A builder turn can take a minute or two. The gateway answers within its own budget
  // (BUILDER_SYNC_SECONDS, 120 s, then 202), so the forwarding must wait longer than that:
  // its default of 30 s dropped live turns (#168).
  experimental: { proxyTimeout: 200_000 },
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${gateway}/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Frame-Options", value: "DENY" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "no-referrer" },
        ],
      },
    ];
  },
};

export default config;
