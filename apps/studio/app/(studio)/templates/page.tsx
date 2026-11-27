"use client";

import { useEffect, useState } from "react";
import { listTemplates, type Template } from "@/lib/data";
import { PageHeader } from "@/components/studio/page-header";
import { TemplateGalleryCard } from "@/components/studio/template-card";
import { Skeleton } from "@/components/ui/skeleton";

export default function Page() {
  const [templates, setTemplates] = useState<Template[] | null>(null);
  useEffect(() => {
    listTemplates().then(setTemplates);
  }, []);

  const groups = templates
    ? [...new Set(templates.map((t) => t.group))].map((g) => ({ group: g, items: templates.filter((t) => t.group === g) }))
    : null;

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      <PageHeader title="Templates" description="Starter prompts for common agents. Pick one and refine it in conversation." />
      {groups ? (
        <div className="mt-8 flex flex-col gap-8">
          {groups.map(({ group, items }) => (
            <section key={group} aria-labelledby={`g-${group}`}>
              <h2 id={`g-${group}`} className="text-xl font-semibold text-text">
                {group}
              </h2>
              <ul className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {items.map((t) => (
                  <TemplateGalleryCard key={t.id} template={t} />
                ))}
              </ul>
            </section>
          ))}
        </div>
      ) : (
        <Skeleton className="mt-8 h-40 rounded-card" />
      )}
    </div>
  );
}
