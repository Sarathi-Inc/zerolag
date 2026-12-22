"use client";

import { Hourglass } from "lucide-react";
import type { SharedProject } from "@/lib/data";
import { BackToAgents } from "@/components/studio/agent-header";
import { Avatar } from "@/components/studio/agent-row";
import { Session } from "@/components/studio/project-test";
import { MakeCopyButton } from "@/components/studio/make-copy";

/** The page of a chat or io agent shared with the person for use: who shared it, then its Try
 *  page only (their own test session, on their account). No tabs: its build, runs, learning and
 *  sharing are the owner's. */
export function SharedAgentTry({ project }: { project: SharedProject }) {
  const page = project.tryPage;
  return (
    <div className="flex flex-col gap-6">
      <header className="flex min-w-0 items-start gap-3">
        <BackToAgents />
        <Avatar name={project.title} tone="deployed" size="lg" />
        <div className="min-w-0 flex-1">
          <h1 className="min-w-0 truncate text-2xl leading-9 font-semibold text-text md:text-[28px]">{project.title}</h1>
          <p className="mt-1 text-[14px] text-muted">{`Shared by ${project.ownerEmail}`}</p>
        </div>
        <MakeCopyButton projectId={project.id} />
      </header>
      {page ? (
        <Session projectId={project.id} name={project.title} template={page.template} hasMemory={page.hasMemory} shared />
      ) : (
        <p role="status" className="flex items-center gap-2 rounded-card border border-border bg-surface-muted px-4 py-3 text-[15px] text-text">
          <Hourglass className="size-4 shrink-0 text-muted" aria-hidden="true" />
          This agent isn&apos;t ready to try yet.
        </p>
      )}
    </div>
  );
}
