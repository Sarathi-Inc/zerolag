"use client";

import { useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import { createDraft } from "@/lib/data";
import { useStoreHydrated } from "@/lib/store";
import { Skeleton } from "@/components/ui/skeleton";

/** Starts an empty draft and moves to its conversation. */
export default function Page() {
  const router = useRouter();
  const started = useRef(false);
  const hydrated = useStoreHydrated();

  useEffect(() => {
    if (!hydrated || started.current) return;
    started.current = true;
    createDraft("").then((id) => router.replace(`/agents/new/${id}`));
  }, [hydrated, router]);

  return (
    <div className="mx-auto flex w-full max-w-[820px] flex-col gap-4 pt-4" aria-busy="true">
      <span className="sr-only">Starting a new agent…</span>
      <Skeleton className="h-7 w-40" />
      <Skeleton className="h-24 w-full rounded-card" />
    </div>
  );
}
