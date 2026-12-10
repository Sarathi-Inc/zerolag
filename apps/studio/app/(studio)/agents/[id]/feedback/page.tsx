"use client";

import { MessageSquareText } from "lucide-react";
import { useProject } from "@/components/studio/agent-context";
import { EmptyState } from "@/components/studio/empty-state";
import { ProjectFeedback } from "@/components/studio/project-feedback";

export default function Page() {
  // only an agent Zerolag built has feedback; sample agents have none
  const project = useProject();
  return project ? (
    <ProjectFeedback
      projectId={project.draft.id}
      hasMemory={!!project.draft.prd?.memory}
      template={project.draft.prd?.template ?? "chat"}
    />
  ) : (
    <EmptyState icon={MessageSquareText} title="No feedback yet" body="Ratings appear here for agents Zerolag builds." />
  );
}
