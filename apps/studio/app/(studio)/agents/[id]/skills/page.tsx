"use client";

import { useEffect, useState } from "react";
import { Layers, Plus } from "lucide-react";
import { listSkills, listTools, saveSkill, setSkillEnabled, type Skill } from "@/lib/data";
import { useStudio } from "@/lib/store";
import { useAgent } from "@/components/studio/agent-context";
import { EmptyState } from "@/components/studio/empty-state";
import { SkillSheet } from "@/components/studio/skill-sheet";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";

export default function Page() {
  const { id } = useAgent();
  const [skills, setSkills] = useState<Skill[] | null>(null);
  const [toolNames, setToolNames] = useState<string[]>([]);
  const [editing, setEditing] = useState<{ skill: Skill | null } | null>(null);
  const added = useStudio((s) => s.addedSkills);
  const overrides = useStudio((s) => s.skillOverrides);

  useEffect(() => {
    let live = true;
    listSkills(id).then((x) => live && setSkills(x));
    return () => {
      live = false;
    };
  }, [id, added, overrides]);

  useEffect(() => {
    let live = true;
    listTools(id).then((t) => live && setToolNames(t.map((x) => x.name)));
    return () => {
      live = false;
    };
  }, [id]);

  const newButton = (
    <Button onClick={() => setEditing({ skill: null })}>
      <Plus aria-hidden="true" /> New skill
    </Button>
  );

  return (
    <section aria-labelledby="skills-h" className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-3">
        <h2 id="skills-h" className="text-xl font-semibold text-text">Skills</h2>
        {skills && skills.length > 0 ? newButton : null}
      </div>
      {!skills ? (
        <div aria-busy="true" className="flex flex-col gap-3">
          {[0, 1, 2].map((n) => <Skeleton key={n} className="h-[74px] rounded-card" />)}
        </div>
      ) : skills.length === 0 ? (
        <EmptyState
          icon={Layers}
          title="Add a skill"
          body="A skill is a reusable procedure, like checking an order or answering a refund question."
          action={newButton}
        />
      ) : (
        <ul aria-label="Skills" className="divide-y divide-border rounded-card border border-border bg-surface">
          {skills.map((s) => (
            <li key={s.id} className="flex items-center gap-3 p-4">
              <span className="flex size-10 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary">
                <Layers className="size-5" aria-hidden="true" />
              </span>
              <button
                type="button"
                onClick={() => setEditing({ skill: s })}
                className="min-w-0 flex-1 rounded-input text-left outline-none focus-visible:ring-2 focus-visible:ring-primary"
              >
                <span className="block truncate text-[15px] font-semibold text-text">{s.name}</span>
                <span className="block truncate text-[13px] text-muted">{s.description}</span>
              </button>
              <span className="shrink-0 text-[13px] text-muted">v{s.version}</span>
              <StatusChip status={s.status} className="shrink-0" />
              <Switch
                aria-label={`Enable ${s.name}`}
                checked={s.enabled}
                onCheckedChange={(on) => void setSkillEnabled(s.id, on)}
              />
            </li>
          ))}
        </ul>
      )}
      <SkillSheet
        open={!!editing}
        skill={editing?.skill ?? null}
        toolNames={toolNames}
        onOpenChange={(o) => !o && setEditing(null)}
        onSave={(input, sid) => saveSkill(id, input, sid)}
      />
    </section>
  );
}
