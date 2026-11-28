import { api } from "../api";
import type { ModelToken } from "./types";

/** The person's own (dev) model tokens that still work, newest first. Revoked ones drop out. */
export async function listTokens(): Promise<ModelToken[]> {
  const all = await api<ModelToken[]>("/api/model-tokens");
  return all.filter((t) => !t.revoked_at);
}

/** The plaintext is returned here once and never stored. */
export async function createToken(name: string): Promise<{ token: ModelToken; plaintext: string }> {
  const r = await api<{ id: string; name: string; prefix: string; token: string }>("/api/model-tokens", {
    method: "POST",
    body: { name: name.trim() },
  });
  const token: ModelToken = {
    id: r.id,
    name: r.name,
    purpose: "dev",
    prefix: r.prefix,
    created_at: new Date().toISOString(),
    last_used_at: null,
    revoked_at: null,
  };
  return { token, plaintext: r.token };
}

/** Stops the token at once: the next call with it gets 401. */
export async function revokeToken(id: string): Promise<void> {
  await api<void>(`/api/model-tokens/${encodeURIComponent(id)}`, { method: "DELETE" });
}
