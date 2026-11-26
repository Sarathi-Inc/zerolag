// The home page's "Describe a new agent" box hands its text to the builder session it starts.
// It goes through sessionStorage (this tab only), never the URL: a description can name people
// and systems, and URLs end up in history and logs. The builder fills its composer with it, once;
// the person still presses Send.

import { canBuild } from "@/app/header";

const KEY = "ab.builder.first-message";

export function stashMessage(store: Pick<Storage, "setItem">, text: string): void {
  try {
    store.setItem(KEY, text);
  } catch {
    // No storage: the builder opens with an empty composer.
  }
}

export function takeMessage(store: Pick<Storage, "getItem" | "removeItem">): string | null {
  try {
    const text = store.getItem(KEY);
    store.removeItem(KEY);
    return text?.trim() || null;
  } catch {
    return null;
  }
}

export function describeBoxShown(roles: string[]): boolean {
  return canBuild(roles);
}
