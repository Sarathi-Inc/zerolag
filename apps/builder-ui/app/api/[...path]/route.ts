// /api/* forwarded unchanged to the gateway (ADR 0013 §7), at runtime: the gateway's
// address is the deployment's (GATEWAY_URL), read when the server runs, not when the
// image is built, so one image serves any install (ADR 0017, #222). The browser only
// ever talks to this origin, so the gateway needs no CORS.

import { target } from "@/lib/proxy";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const HOP_BY_HOP = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
  "host",
  "content-length",
]);

function gateway(): string {
  return (process.env.GATEWAY_URL ?? "http://127.0.0.1:8480").replace(/\/+$/, "");
}


async function forward(request: Request, { params }: { params: Promise<{ path: string[] }> }) {
  const { path } = await params;
  const url = new URL(request.url);
  const headers = new Headers();
  request.headers.forEach((value, key) => {
    if (!HOP_BY_HOP.has(key.toLowerCase())) headers.set(key, value);
  });
  const hasBody = !["GET", "HEAD"].includes(request.method);
  // A builder turn can take a minute or two (the gateway answers within 120 s, then 202).
  const upstream = await fetch(target(gateway(), path, url.search), {
    method: request.method,
    headers,
    body: hasBody ? request.body : undefined,
    // @ts-expect-error: Node's fetch needs this to stream a request body (uploads)
    duplex: hasBody ? "half" : undefined,
    redirect: "manual",
    signal: AbortSignal.timeout(200_000),
  });
  const out = new Headers();
  upstream.headers.forEach((value, key) => {
    if (!HOP_BY_HOP.has(key.toLowerCase()) && key.toLowerCase() !== "content-encoding") {
      out.set(key, value);
    }
  });
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export const GET = forward;
export const POST = forward;
export const PUT = forward;
export const PATCH = forward;
export const DELETE = forward;
