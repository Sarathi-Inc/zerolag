import { useStudio } from "./store";

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
  ) {
    super(detail);
    this.name = "ApiError";
  }
}

interface ApiOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
}

function detailOf(data: unknown, fallback: string): string {
  const d = (data as { detail?: unknown } | null)?.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d) && d.length) {
    const first = d[0] as { msg?: string };
    if (first?.msg) return first.msg;
  }
  return fallback;
}

/** What to tell the person about a failed call: the API's own sentence when there is one. */
export function errorMessage(e: unknown, fallback = "Something went wrong — try again."): string {
  return e instanceof ApiError && e.detail ? e.detail : fallback;
}

/** Full-page navigation (drops in-memory state) to sign-in, remembering where the user was. */
export function redirectToSignIn() {
  useStudio.getState().clearFullNames();
  const here = window.location.pathname + window.location.search;
  // eslint-disable-next-line @next/next/no-location-assign-relative-destination
  window.location.assign("/sign-in?next=" + encodeURIComponent(here));
}

/** Same-origin JSON call to the Zerolag API. Throws ApiError on non-2xx. */
export async function api<T>(path: string, opts: ApiOptions = {}): Promise<T> {
  const method = opts.method ?? "GET";
  const res = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: method === "GET" ? undefined : { "Content-Type": "application/json" },
    body: opts.body === undefined ? (method === "GET" ? undefined : "{}") : JSON.stringify(opts.body),
  });
  if (res.ok) {
    if (res.status === 204) return undefined as T;
    return (await res.json()) as T;
  }
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    /* non-JSON error body */
  }
  const err = new ApiError(res.status, detailOf(data, res.statusText || "Something went wrong"));
  if (res.status === 401 && !path.startsWith("/api/auth/") && typeof window !== "undefined") {
    redirectToSignIn();
  }
  throw err;
}

/**
 * Only same-origin paths are valid redirect targets. Resolving through URL
 * matches what the browser will do (it strips tabs and newlines, so
 * "/\t/evil.com" would otherwise become "//evil.com").
 */
export function safeNext(next: string | null | undefined, fallback: string): string {
  if (!next) return fallback;
  try {
    // Also judge the percent-decoded form, in case something downstream decodes it.
    if (/[\u0000-\u001f]|^\/[\\/]/.test(decodeURIComponent(next))) return fallback;
    const origin = "http://zerolag.invalid";
    const url = new URL(next, origin);
    if (url.origin !== origin || !url.pathname.startsWith("/") || url.pathname.startsWith("//")) return fallback;
    return url.pathname + url.search + url.hash;
  } catch {
    return fallback;
  }
}
