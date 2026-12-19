"use client";

import Link from "next/link";
import { ChevronLeft } from "lucide-react";
import { PageHeader } from "@/components/studio/page-header";
import { PersonalAccess } from "@/components/studio/settings/personal-access";

export default function Page() {
  return (
    <div className="mx-auto w-full max-w-[860px] pt-6 md:pt-8">
      <Link href="/settings" className="inline-flex items-center gap-1 text-[13px] text-muted hover:text-text">
        <ChevronLeft className="size-4" aria-hidden="true" /> Settings
      </Link>
      <div className="mt-2">
        <PageHeader
          title="Personal access"
          description="Let your own AI tools, such as Claude Code, ask your AI employees for work. One personal token, one MCP server."
        />
      </div>
      <p className="mt-3 text-[13px] text-muted">
        New to this? Read the{" "}
        <Link href="/docs" className="font-medium text-text underline underline-offset-4">
          docs
        </Link>{" "}
        and give your AI tool the{" "}
        <Link href="/docs/skills" className="font-medium text-text underline underline-offset-4">
          skill links
        </Link>
        .
      </p>
      <section aria-label="Personal tokens" className="mt-6 rounded-card border border-border bg-surface p-5">
        <PersonalAccess />
      </section>
    </div>
  );
}
