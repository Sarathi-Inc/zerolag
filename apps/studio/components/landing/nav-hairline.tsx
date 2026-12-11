"use client";

import { useSyncExternalStore, type ReactNode } from "react";

function subscribe(notify: () => void) {
  window.addEventListener("scroll", notify, { passive: true });
  return () => window.removeEventListener("scroll", notify);
}

/** The sticky header; a hairline appears under it once the page scrolls. */
export function NavHairline({ children }: { children: ReactNode }) {
  const scrolled = useSyncExternalStore(
    subscribe,
    () => window.scrollY > 8,
    () => false,
  );
  return <header className={scrolled ? "nav scrolled" : "nav"}>{children}</header>;
}
