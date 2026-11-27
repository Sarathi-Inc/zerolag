"use client";

import { useEffect, useState } from "react";
import { History } from "lucide-react";
import { toast } from "sonner";
import { listVersions, type Version } from "@/lib/data";
import { useAgent } from "@/components/studio/agent-context";
import { EmptyState } from "@/components/studio/empty-state";
import { VersionRow } from "@/components/studio/version-row";
import { Skeleton } from "@/components/ui/skeleton";

export default function Page() {
  const { id } = useAgent();
  const [versions, setVersions] = useState<Version[] | null>(null);

  useEffect(() => {
    let live = true;
    listVersions(id).then((x) => live && setVersions(x));
    return () => {
      live = false;
    };
  }, [id]);

  function restore(from: Version) {
    setVersions((xs) => {
      if (!xs) return xs;
      const n = Math.max(0, ...xs.map((x) => Number(x.id.replace(/^v/, "")) || 0)) + 1;
      const next: Version = {
        id: `v${n}`,
        summary: `Restored from ${from.id}: ${from.summary}`,
        author: "Aankit Roy",
        source: "restore",
        createdAt: new Date().toISOString(),
        current: true,
      };
      return [next, ...xs.map((x) => ({ ...x, current: false }))];
    });
    toast(`Restored ${from.id} as a new version`);
  }

  return (
    <section aria-labelledby="ver-h" className="flex flex-col gap-4">
      <h2 id="ver-h" className="text-xl font-semibold text-text">Versions</h2>
      {!versions ? (
        <div aria-busy="true" className="flex flex-col gap-3">
          {[0, 1, 2].map((n) => <Skeleton key={n} className="h-[72px] rounded-card" />)}
        </div>
      ) : versions.length === 0 ? (
        <EmptyState icon={History} title="No versions yet" body="Each change the builder makes is saved as a version you can restore." />
      ) : (
        <ul aria-label="Versions" className="divide-y divide-border rounded-card border border-border bg-surface">
          {versions.map((v) => <VersionRow key={v.id} version={v} onRestore={restore} />)}
        </ul>
      )}
    </section>
  );
}
