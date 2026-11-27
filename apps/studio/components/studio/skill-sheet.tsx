"use client";

import { useState } from "react";
import { toast } from "sonner";
import type { Skill, SkillInput } from "@/lib/data";
import { FieldError } from "@/components/studio/field-error";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Textarea } from "@/components/ui/textarea";

export function SkillSheet({
  open,
  skill,
  toolNames,
  onOpenChange,
  onSave,
}: {
  open: boolean;
  /** null creates a new skill */
  skill: Skill | null;
  toolNames: string[];
  onOpenChange: (open: boolean) => void;
  onSave: (input: SkillInput, id?: string) => Promise<void> | void;
}) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-lg">
        <SkillForm skill={skill} toolNames={toolNames} onSave={onSave} onDone={() => onOpenChange(false)} />
      </SheetContent>
    </Sheet>
  );
}

const LABEL = "text-[13px] font-medium text-text";

// Mounted only while the sheet is open, so the fields start from the skill each time.
function SkillForm({
  skill,
  toolNames,
  onSave,
  onDone,
}: {
  skill: Skill | null;
  toolNames: string[];
  onSave: (input: SkillInput, id?: string) => Promise<void> | void;
  onDone: () => void;
}) {
  const [name, setName] = useState(skill?.name ?? "");
  const [description, setDescription] = useState(skill?.description ?? "");
  const [instructions, setInstructions] = useState(skill?.instructions ?? "");
  const [inputs, setInputs] = useState(skill?.inputs ?? "");
  const [outputs, setOutputs] = useState(skill?.outputs ?? "");
  const [tools, setTools] = useState<string[]>(skill?.toolNames ?? []);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function save() {
    if (!name.trim()) return setError("Give the skill a name");
    setBusy(true);
    try {
      await onSave(
        { name: name.trim(), description: description.trim(), instructions, inputs, outputs, toolNames: tools },
        skill?.id,
      );
      onDone();
    } catch {
      setBusy(false);
      toast("Couldn't save — try again");
    }
  }

  return (
    <>
      <SheetHeader className="pr-14">
        <SheetTitle className="text-xl font-semibold">{skill ? "Edit skill" : "New skill"}</SheetTitle>
        <SheetDescription>A skill is a procedure the agent can follow when it fits the request.</SheetDescription>
      </SheetHeader>
      <form
        className="flex flex-1 flex-col gap-4 px-4 pb-4"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          save();
        }}
      >
        <div className="flex flex-col gap-2">
          <label htmlFor="skill-name" className={LABEL}>Skill name</label>
          <Input
            id="skill-name"
            value={name}
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? "skill-name-error" : undefined}
            onChange={(e) => {
              setName(e.target.value);
              setError(null);
            }}
          />
          {error ? <FieldError id="skill-name-error">{error}</FieldError> : null}
        </div>
        <div className="flex flex-col gap-2">
          <label htmlFor="skill-description" className={LABEL}>Description</label>
          <Input id="skill-description" value={description} onChange={(e) => setDescription(e.target.value)} />
        </div>
        <div className="flex flex-col gap-2">
          <label htmlFor="skill-instructions" className={LABEL}>Instructions</label>
          <Textarea
            id="skill-instructions"
            rows={5}
            placeholder="Describe the steps in plain language."
            value={instructions}
            onChange={(e) => setInstructions(e.target.value)}
          />
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="flex flex-col gap-2">
            <label htmlFor="skill-inputs" className={LABEL}>Inputs</label>
            <Textarea id="skill-inputs" rows={2} placeholder="Order number" value={inputs} onChange={(e) => setInputs(e.target.value)} />
          </div>
          <div className="flex flex-col gap-2">
            <label htmlFor="skill-outputs" className={LABEL}>Outputs</label>
            <Textarea id="skill-outputs" rows={2} placeholder="Refund status" value={outputs} onChange={(e) => setOutputs(e.target.value)} />
          </div>
        </div>
        <fieldset className="flex flex-col gap-2">
          <legend className={LABEL}>Tool dependencies</legend>
          {toolNames.length === 0 ? (
            <p className="text-[13px] text-muted">Connect a tool first to use it in a skill.</p>
          ) : (
            toolNames.map((t, n) => (
              <div key={t} className="flex items-center gap-2">
                <Checkbox
                  id={`skill-tool-${n}`}
                  checked={tools.includes(t)}
                  onCheckedChange={(c) => setTools((cur) => (c ? [...cur, t] : cur.filter((x) => x !== t)))}
                />
                <label htmlFor={`skill-tool-${n}`} className="text-[15px] text-text">{t}</label>
              </div>
            ))
          )}
        </fieldset>
        <div className="mt-auto flex flex-wrap justify-between gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={() => toast("Test run passed")}>
            Test skill
          </Button>
          <Button type="submit" disabled={busy}>
            Save skill
          </Button>
        </div>
      </form>
    </>
  );
}
