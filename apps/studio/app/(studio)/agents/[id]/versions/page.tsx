"use client";

import { useEffect, useState } from "react";
import { History } from "lucide-react";
import { toast } from "sonner";
import { listVersions, restoreVersion, type Version } from "@/lib/data";
import { useAgent, useProject } from "@/components/studio/agent-context";
import { ProjectVersions } from "@/components/studio/project-versions";
import { EmptyState } from "@/components/studio/empty-state";
import { VersionRow } from "@/components/studio/version-row";
import { Skeleton } from "@/components/ui/skeleton";

function SamplePage() {
  const { id } = useAgent();
  const [versions, setVersions] = useState<Version[] | null>(null);

  useEffect(() => {
    let live = true;
    listVersions(id).then((x) => live && setVersions(x));
    return () => {
      live = false;
    };
  }, [id]);

  async function restore(from: Version) {
    await restoreVersion(id, from.id);
    setVersions(await listVersions(id));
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

export default function Page() {
  // a real agent's plan versions come from the API; sample agents (UI kit, sweep) keep their fixtures
  const project = useProject();
  return project ? <ProjectVersions projectId={project.draft.id} /> : <SamplePage />;
}
