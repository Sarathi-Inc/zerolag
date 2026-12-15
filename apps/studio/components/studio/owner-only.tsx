import { Lock } from "lucide-react";

/** What a collaborator sees in place of something only the agent's owner does. */
export const OWNER_ONLY_DEPLOY = "Only the agent's owner can deploy it or change how it runs.";
export const OWNER_ONLY_KNOWLEDGE = "Only the agent's owner can add or remove its knowledge.";

/** A quiet note in place of an owner-only control. */
export function OwnerOnly({ text }: { text: string }) {
  return (
    <p role="note" className="flex items-center gap-2 rounded-card border border-border bg-surface px-4 py-3 text-[15px] text-muted">
      <Lock className="size-4 shrink-0" aria-hidden="true" />
      {text}
    </p>
  );
}
