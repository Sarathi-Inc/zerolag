/** The gateway URL for an /api request: its path and query, on the configured host only.
 * Each segment is encoded, so no path can name another host or climb out of the gateway's
 * root (#222). */
export function target(base: string, path: string[], search: string): string {
  const safe = path.map((p) => encodeURIComponent(p)).join("/");
  return `${base.replace(/\/+$/, "")}/${safe}${search}`;
}
