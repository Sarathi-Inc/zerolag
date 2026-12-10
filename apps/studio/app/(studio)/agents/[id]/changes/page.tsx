"use client";

import { History } from "lucide-react";
import { useProject } from "@/components/studio/agent-context";
import { EmptyState } from "@/components/studio/empty-state";
import { ProjectChanges } from "@/components/studio/project-changes";

export default function Page() {
  // only an agent Zerolag built has versions and saved tests; sample agents have none
  const project = useProject();
  return project ? (
    <ProjectChanges projectId={project.draft.id} template={project.draft.prd?.template ?? "chat"} />
  ) : (
    <EmptyState icon={History} title="No changes yet" body="Versions and saved tests appear here for agents Zerolag builds." />
  );
}
