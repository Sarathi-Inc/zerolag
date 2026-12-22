"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { errorMessage } from "@/lib/api";
import { groupBySource, listSkills, sharedByLine, type SkillSummary } from "@/lib/skills";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

export const PICKER_EMPTY = "You have no skills to add yet.";
export const PICKER_ALL_ADDED = "Every skill you have is already added.";
export const PICKER_NO_MATCH = "No skill matches that.";

/** What the picker lists: the library minus `exclude`, narrowed by `query` (name or description). */
export function pickable(skills: SkillSummary[], exclude: string[], query: string): SkillSummary[] {
  const q = query.trim().toLowerCase();
  return skills.filter(
    (s) => !exclude.includes(s.name) && (!q || s.name.toLowerCase().includes(q) || s.description.toLowerCase().includes(q)),
  );
}

/** The sentence under an empty list: nothing in the library, all added, or no match. */
export function emptyLine(skills: SkillSummary[], exclude: string[], query: string): string {
  if (skills.length === 0) return PICKER_EMPTY;
  if (pickable(skills, exclude, "").length === 0) return PICKER_ALL_ADDED;
  return query.trim() ? PICKER_NO_MATCH : PICKER_EMPTY;
}

function PickerBody({
  exclude,
  onPick,
  onClose,
}: {
  exclude: string[];
  onPick: (skill: SkillSummary) => void | Promise<void>;
  onClose: () => void;
}) {
  const [skills, setSkills] = useState<SkillSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    listSkills().then(
      (list) => live && setSkills(list),
      (e) => live && setError(errorMessage(e, "Couldn't load your skills.")),
    );
    return () => {
      live = false;
    };
  }, []);

  const shown = skills ? pickable(skills, exclude, query) : [];
  async function choose(s: SkillSummary) {
    if (busy) return;
    setBusy(true);
    try {
      await onPick(s);
      onClose();
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  }

  return (
    <>
      {error ? (
        <p role="alert" className="text-[14px] text-danger">
          {error}
        </p>
      ) : null}
      {skills === null && !error ? (
        <Skeleton className="h-24 rounded-card" />
      ) : skills ? (
        <div className="flex flex-col gap-3">
          {skills.length > 4 ? (
            <Input aria-label="Search skills" placeholder="Search skills" value={query} onChange={(e) => setQuery(e.target.value)} />
          ) : null}
          {shown.length ? (
            <div className="flex max-h-[50vh] flex-col gap-3 overflow-y-auto">
              {groupBySource(shown).map((g) => (
                <section key={g.source} aria-label={g.label} className="flex flex-col gap-1">
                  <h3 className="text-[11.5px] font-bold tracking-[0.08em] text-ink-3 uppercase">{g.label}</h3>
                  <ul className="flex flex-col gap-1">
                    {g.skills.map((s) => (
                      <li key={`${s.owner_id ?? ""}/${s.name}`}>
                        <button
                          type="button"
                          aria-label={`Add ${s.name}`}
                          disabled={busy}
                          onClick={() => void choose(s)}
                          className="flex w-full min-w-0 flex-col items-start rounded-button px-2 py-1.5 text-left hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none disabled:opacity-50"
                        >
                          <span className="font-medium text-text">{s.name}</span>
                          <span className="text-[13px] text-muted">{s.description}</span>
                          {sharedByLine(s) ? <span className="text-[12.5px] text-ink-3">{sharedByLine(s)}</span> : null}
                        </button>
                      </li>
                    ))}
                  </ul>
                </section>
              ))}
            </div>
          ) : (
            <p className="text-[14px] text-muted">{emptyLine(skills, exclude, query)}</p>
          )}
          <p className="text-[13px] text-muted">
            Write or import your own on the{" "}
            <Link href="/skills" className="text-primary underline underline-offset-2">
              Skills page
            </Link>
            .
          </p>
        </div>
      ) : null}
    </>
  );
}

/** A dialog listing the person's skills (their own and Zerolag's) to add one to an agent's plan
 *  or to a message. `onPick` runs when one is chosen; the dialog closes after it resolves. */
export function SkillPicker({
  open,
  onOpenChange,
  exclude = [],
  title = "Add a skill",
  description = "A skill is a set of steps the agent loads when a job calls for it.",
  onPick,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  exclude?: string[];
  title?: string;
  description?: string;
  onPick: (skill: SkillSummary) => void | Promise<void>;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {/* the content unmounts when closed, so each opening loads the library afresh */}
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="text-xl font-semibold">{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <PickerBody exclude={exclude} onPick={onPick} onClose={() => onOpenChange(false)} />
        <DialogFooter>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
