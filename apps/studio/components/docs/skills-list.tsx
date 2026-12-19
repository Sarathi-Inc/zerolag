"use client";

import { Copy } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { SKILL_DOES, copyLink, type ReferenceSkill } from "@/lib/docs";
import { Code, TextLink } from "./prose";
import { useReference } from "./use-reference";

async function copy(url: string) {
  toast((await copyLink(url)) ? "Link copied" : "Couldn't copy the link. Select it and copy it yourself.");
}

/** Each skill for your AI tool: title, summary, version, its address to copy, and what it does. */
export function SkillsView({ skills }: { skills: ReferenceSkill[] }) {
  return (
    <div className="flex flex-col gap-6">
      <p className="max-w-[720px] rounded-input border border-border bg-surface-muted p-4 text-[14px] leading-relaxed text-muted">
        These skills are for your own AI tool, such as Claude Code: instructions it reads to work with Zerolag for you.
        They are not the skills your agents load. Those live in your account, on the <TextLink href="/skills">Skills</TextLink>{" "}
        page.
      </p>
      <ul className="flex flex-col gap-4">
        {skills.map((s) => (
          <li key={s.name} className="flex flex-col gap-3 rounded-card border border-border bg-surface p-5">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h2 id={`skill-${s.name}`} className="text-[18px] font-semibold tracking-tight text-text">{s.title}</h2>
              <span className="text-[13px] text-muted">Version {s.version}</span>
            </div>
            <p className="text-[14px] text-muted">{s.summary}</p>
            {SKILL_DOES[s.name] ? (
              <div className="flex flex-col gap-1">
                <h3 className="text-[13px] font-semibold text-text">What it does</h3>
                <p className="text-[14px] text-muted">{SKILL_DOES[s.name]}</p>
              </div>
            ) : null}
            <div className="flex flex-wrap items-center gap-2">
              <Code>{s.url}</Code>
              <Button variant="secondary" size="sm" aria-describedby={`skill-${s.name}`} onClick={() => void copy(s.url)}>
                <Copy aria-hidden="true" /> Copy link
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function SkillsList() {
  const { reference, error } = useReference();
  if (error) return <p className="text-muted">{error}</p>;
  if (!reference) return <Skeleton className="h-48 w-full" />;
  return <SkillsView skills={reference.skills} />;
}
