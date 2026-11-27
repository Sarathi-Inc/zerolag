"use client";

import { useEffect } from "react";
import { hydrateStudioStore } from "@/lib/store";

/** Restores the session store from storage once, after mount. */
export function StoreHydrator() {
  useEffect(() => {
    hydrateStudioStore();
  }, []);
  return null;
}
