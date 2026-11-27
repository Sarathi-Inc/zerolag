"use client";

import { useSyncExternalStore } from "react";

/** Live match for a CSS media query; false on the server. */
export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (notify) => {
      const mql = window.matchMedia(query);
      mql.addEventListener("change", notify);
      return () => mql.removeEventListener("change", notify);
    },
    () => window.matchMedia(query).matches,
    () => false,
  );
}

export const DESKTOP = "(min-width: 1280px)";
export const MOBILE = "(max-width: 767px)";
export const REDUCED_MOTION = "(prefers-reduced-motion: reduce)";
