"use client";

import { useEffect, useState } from "react";
import { REFERENCE_ERROR, getReference, type Reference } from "@/lib/docs";

/** Loads the public reference once. `error` is a plain sentence. */
export function useReference(): { reference: Reference | null; error: string | null } {
  const [reference, setReference] = useState<Reference | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    getReference().then(
      (r) => live && setReference(r),
      () => live && setError(REFERENCE_ERROR),
    );
    return () => {
      live = false;
    };
  }, []);
  return { reference, error };
}
