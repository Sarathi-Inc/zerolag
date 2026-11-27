"use client";

import { useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { createDraft } from "@/lib/data";
import { Skeleton } from "@/components/ui/skeleton";

/** Starts an empty project and moves to its conversation. */
export default function Page() {
  const router = useRouter();
  /** one project per visit, even when strict mode runs the effect twice */
  const draft = useRef<Promise<string> | null>(null);

  useEffect(() => {
    let live = true;
    draft.current ??= createDraft("").then((d) => d.id);
    draft.current.then(
      (id) => {
        // the reader may have left while the project was being made
        if (live) router.replace(`/agents/new/${id}`);
      },
      () => {
        if (!live) return;
        toast("Couldn't start a new agent — try again.");
        router.replace("/agents");
      },
    );
    return () => {
      live = false;
    };
  }, [router]);

  return (
    <div className="mx-auto flex w-full max-w-[820px] flex-col gap-4 pt-4" aria-busy="true">
      <span className="sr-only">Starting a new agent…</span>
      <Skeleton className="h-7 w-40" />
      <Skeleton className="h-24 w-full rounded-card" />
    </div>
  );
}
