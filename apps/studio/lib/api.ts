import { useStudio } from "./store";

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
    /** False when `detail` is only the HTTP reason phrase (no sentence from the API). */
    public fromApi = true,
  ) {
    super(detail);
    this.name = "ApiError";
  }
}

interface ApiOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
}

function detailOf(data: unknown): string | null {
  const d = (data as { detail?: unknown } | null)?.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d) && d.length) {
    const first = d[0] as { msg?: string };
    if (first?.msg) return first.msg;
  }
  return null;
}

/** What to tell the person about a failed call: the API's own sentence when there is one.
 * A server error without one (a bare "Internal Server Error") gets the plain fallback. */
export function errorMessage(e: unknown, fallback = "Something went wrong — try again."): string {
  if (!(e instanceof ApiError) || !e.detail) return fallback;
  return e.status >= 500 && !e.fromApi ? fallback : e.detail;
}

// Set while the person signs out: the 401s that pages' polls get meanwhile must not race the
// sign-out's own navigation with a sign-in link that would bring them back.
let signingOut = false;

/** Signs out by full-page navigation: in-memory state and every poll go with the page. */
export async function signOutAndLeave(signOut: () => Promise<unknown>): Promise<boolean> {
  signingOut = true;
  try {
    await signOut();
  } catch (err) {
    // 401 means the session was already gone; anything else keeps the user here.
    if (!(err instanceof ApiError && err.status === 401)) {
      signingOut = false;
      return false;
    }
  }
  useStudio.getState().clearFullNames();
  // eslint-disable-next-line @next/next/no-location-assign-relative-destination
  window.location.assign("/sign-in");
  return true;
}

/** Full-page navigation (drops in-memory state) to sign-in, remembering where the user was. */
export function redirectToSignIn() {
  if (signingOut) return;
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
  const detail = detailOf(data);
  const err = new ApiError(res.status, detail ?? (res.statusText || "Something went wrong"), detail !== null);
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

/** `path` carrying a safe `next` on to the following page (sign-in → sign-up → onboarding), so
 *  someone who arrived from an invite link lands back on it; `path` alone when there is none. */
export function withNext(path: string, next: string | null | undefined): string {
  const safe = safeNext(next, "");
  return safe ? `${path}?next=${encodeURIComponent(safe)}` : path;
}
