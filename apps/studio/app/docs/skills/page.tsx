import type { Metadata } from "next";
import { SkillsList } from "@/components/docs/skills-list";
import { DocsTitle } from "@/components/docs/prose";

export const metadata: Metadata = { title: "Skills" };

export default function SkillsPage() {
  return (
    <>
      <DocsTitle
        title="Skills for your AI tool"
        lead="Give your AI tool these links. Each skill tells it how to work with Zerolag: what to ask, what to show you, and what never to do without your yes."
      />
      <SkillsList />
    </>
  );
}
