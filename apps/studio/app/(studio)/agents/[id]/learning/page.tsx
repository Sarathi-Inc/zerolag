"use client";

import { useEffect, useState } from "react";
import { History } from "lucide-react";
import { toast } from "sonner";
import { listVersions, restoreVersion, type Version } from "@/lib/data";
import { useAgent, useEmployee, useIsCollaborator, useProject, useRole } from "@/components/studio/agent-context";
import { EmptyState } from "@/components/studio/empty-state";
import { ProjectChanges } from "@/components/studio/project-changes";
import { ProjectFeedback } from "@/components/studio/project-feedback";
import { SelfImprovement } from "@/components/studio/self-improvement";
import { VersionRow } from "@/components/studio/version-row";
import { Skeleton } from "@/components/ui/skeleton";

/** A sample agent (UI kit, sweep) keeps its fixture versions. */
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
      <h2 id="ver-h" className="text-xl font-semibold text-text">
        Versions
      </h2>
      {!versions ? (
        <div aria-busy="true" className="flex flex-col gap-3">
          {[0, 1, 2].map((n) => (
            <Skeleton key={n} className="h-[72px] rounded-card" />
          ))}
        </div>
      ) : versions.length === 0 ? (
        <EmptyState icon={History} title="No versions yet" body="Each change the builder makes is saved as a version you can restore." />
      ) : (
        <ul aria-label="Versions" className="divide-y divide-border rounded-card border border-border bg-surface">
          {versions.map((v) => (
            <VersionRow key={v.id} version={v} onRestore={restore} />
          ))}
        </ul>
      )}
    </section>
  );
}

// Learning, for an AI employee and a deployed agent alike: its self-improvement setting (a
// long-running agent's says it has none), a waiting proposal and Improve, then its versions with Go back, its saved tests and the feedback inbox. A long-running agent
// has no improver or saved tests (it says so); its feedback says why it has none.
export default function Page() {
  const project = useProject();
  const employee = useEmployee();
  const collaborator = useIsCollaborator();
  const editor = useRole() === "editor";
  if (!project) return <SamplePage />;
  const template = employee ? "employee" : (project.draft.prd?.template ?? "chat");
  return (
    <div className="flex flex-col gap-10">
      {/* the self-improvement setting is the owner's alone */}
      {collaborator ? null : <SelfImprovement projectId={project.draft.id} />}
      <ProjectChanges projectId={project.draft.id} template={template} collaborator={collaborator} editor={editor} />
      <ProjectFeedback projectId={project.draft.id} hasMemory={!!project.draft.prd?.memory} template={template} collaborator={collaborator} />
    </div>
  );
}
