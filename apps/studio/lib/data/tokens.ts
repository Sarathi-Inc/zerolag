import { sampleTokens } from "../sample/usage";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { ModelToken } from "./types";

export async function listTokens(): Promise<ModelToken[]> {
  await delay();
  const s = useStudio.getState();
  const sample = sampleTokens().map((t) => ({ ...t, revoked_at: s.revokedTokens[t.id] ?? t.revoked_at }));
  return clone([...s.tokens, ...sample]);
}

function randomString(len: number): string {
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
  const bytes = crypto.getRandomValues(new Uint8Array(len));
  return Array.from(bytes, (b) => chars[b % chars.length]).join("");
}

/** The plaintext is returned here once and never stored. */
export async function createToken(name: string): Promise<{ token: ModelToken; plaintext: string }> {
  await delay();
  const plaintext = `zlm_${randomString(32)}`;
  const token: ModelToken = {
    id: `tok-${randomString(8)}`,
    name,
    purpose: "builder",
    prefix: plaintext.slice(0, 12),
    created_at: new Date().toISOString(),
    last_used_at: null,
    revoked_at: null,
  };
  useStudio.getState().addToken(token);
  return { token: clone(token), plaintext };
}

export async function revokeToken(id: string): Promise<void> {
  await delay();
  useStudio.getState().revokeTokenAt(id, new Date().toISOString());
}
