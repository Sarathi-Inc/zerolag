"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { CloudOff, Link2, Plus, Upload, Layers } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { groupBySource, levelLabel, listSkills, sharedByLine, skillHref, uploadSkill, usedByLine, type SkillSummary } from "@/lib/skills";
import { PageHeader } from "@/components/studio/page-header";
import { EmptyState } from "@/components/studio/empty-state";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ImportDialog } from "./import-dialog";
import { NewSkillDialog } from "./new-skill-dialog";

/** The right-hand line of a row: who shared it and how, or how many of the person's agents use it. */
export function rowAside(s: SkillSummary): string {
  const by = sharedByLine(s);
  if (by) return [by, levelLabel(s.level)].filter(Boolean).join(" · ");
  return s.source === "zerolag" ? "" : usedByLine(s.used_by);
}

function Row({ s }: { s: SkillSummary }) {
  return (
    <li>
      <Link
        href={skillHref(s)}
        className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-1 rounded-card border border-border bg-surface px-4 py-3 transition-colors hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
      >
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <b className="truncate text-[15px] font-semibold text-text">{s.name}</b>
          <span className="font-mono text-[11.5px] text-ink-3">v{s.version}</span>
          {s.pending_token_version !== null ? (
            <span className="rounded-full bg-warning/15 px-2 py-0.5 text-xs font-medium text-warning">New version waiting</span>
          ) : null}
        </span>
        <span className="self-center text-[13px] text-muted">{rowAside(s)}</span>
        <span className="col-span-2 truncate text-[14px] text-muted">{s.description}</span>
      </Link>
    </li>
  );
}

/** Skills: the library as a list grouped by where each came from, with New skill, Upload and
 *  Import from link. */
export function SkillList() {
  const router = useRouter();
  const [skills, setSkills] = useState<SkillSummary[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [creating, setCreating] = useState(false);
  const [importing, setImporting] = useState(false);
  const [uploading, setUploading] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let live = true;
    listSkills().then(
      (l) => live && setSkills(l),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [attempt]);

  async function onFile(file: File | undefined) {
    if (!file || uploading) return;
    setUploading(true);
    try {
      const made = await uploadSkill(file);
      toast(`Added ${made.name}.`);
      router.push(`/skills/${encodeURIComponent(made.name)}`);
    } catch (e) {
      toast(errorMessage(e, "Couldn't add that file — try again."));
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  }

  const actions = (
    <>
      <Button variant="secondary" onClick={() => setImporting(true)}>
        <Link2 aria-hidden="true" /> Import from link
      </Button>
      <Button variant="secondary" disabled={uploading} onClick={() => fileRef.current?.click()}>
        <Upload aria-hidden="true" /> Upload
      </Button>
      <Button onClick={() => setCreating(true)}>
        <Plus aria-hidden="true" /> New skill
      </Button>
    </>
  );

  return (
    <div className="mx-auto w-full max-w-[900px] pt-6 md:pt-8">
      <PageHeader
        title="Skills"
        description="Steps you've written down for a kind of job. Agents and Delegate load a skill only when a job calls for it."
        actions={actions}
      />
      <input
        ref={fileRef}
        type="file"
        accept=".zip,.md"
        aria-label="Upload a skill (a zip or a SKILL.md file)"
        className="sr-only"
        tabIndex={-1}
        onChange={(e) => void onFile(e.target.files?.[0])}
      />
      <div className="mt-8 flex flex-col gap-8">
        {failed ? (
          <EmptyState
            icon={CloudOff}
            title="Can't load your skills"
            body="Check your connection and try again."
            action={
              <Button
                onClick={() => {
                  setFailed(false);
                  setAttempt((n) => n + 1);
                }}
              >
                Retry
              </Button>
            }
          />
        ) : !skills ? (
          <Skeleton className="h-60 rounded-card" />
        ) : skills.length === 0 ? (
          <EmptyState
            icon={Layers}
            title="No skills yet"
            body="Write one, upload a zip, or import a skill folder from GitHub."
            action={actions}
          />
        ) : (
          groupBySource(skills).map((g) => (
            <section key={g.source} aria-labelledby={`skills-${g.source}-h`} className="flex flex-col gap-3">
              <h2 id={`skills-${g.source}-h`} className="font-mono text-[11.5px] font-bold tracking-[0.08em] text-ink-3 uppercase">
                {g.label}
              </h2>
              <ul className="flex flex-col gap-2">
                {g.skills.map((s) => (
                  <Row key={`${s.owner_id ?? ""}/${s.name}`} s={s} />
                ))}
              </ul>
            </section>
          ))
        )}
      </div>
      <NewSkillDialog open={creating} onOpenChange={setCreating} />
      <ImportDialog open={importing} onOpenChange={setImporting} />
    </div>
  );
}
