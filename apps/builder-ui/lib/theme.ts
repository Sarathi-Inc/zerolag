// The colour mode someone picked in this browser. "system" follows the operating system, and is
// what anything unreadable falls back to (a garbled value, or storage that throws in private mode).
// app/layout.tsx applies the same rule before paint.

export type Theme = "light" | "dark" | "system";

export const THEME_KEY = "ab.theme";

export function readTheme(store: Pick<Storage, "getItem">): Theme {
  try {
    const value = store.getItem(THEME_KEY);
    return value === "light" || value === "dark" ? value : "system";
  } catch {
    return "system";
  }
}

export function writeTheme(store: Pick<Storage, "setItem" | "removeItem">, theme: Theme): void {
  try {
    if (theme === "system") store.removeItem(THEME_KEY);
    else store.setItem(THEME_KEY, theme);
  } catch {
    // Storage is off: the choice holds for this page view only.
  }
}

export function nextTheme(theme: Theme): Theme {
  return theme === "system" ? "light" : theme === "light" ? "dark" : "system";
}

/** Sets the page's mode: `data-theme` for light or dark, none for the system's. */
export function applyTheme(root: HTMLElement, theme: Theme): void {
  if (theme === "system") delete root.dataset.theme;
  else root.dataset.theme = theme;
}
