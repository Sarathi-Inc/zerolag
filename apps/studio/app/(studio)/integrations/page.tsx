"use client";

import { useEffect, useState } from "react";
import { Search } from "lucide-react";
import { connectIntegration, listIntegrations, type Integration } from "@/lib/data";
import { useStudio } from "@/lib/store";
import { PageHeader } from "@/components/studio/page-header";
import { IntegrationCard } from "@/components/studio/integration-card";
import { EmptyState } from "@/components/studio/empty-state";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";

export default function Page() {
  const [items, setItems] = useState<Integration[] | null>(null);
  const [query, setQuery] = useState("");
  const connected = useStudio((s) => s.connectedIntegrations);

  useEffect(() => {
    let live = true;
    listIntegrations().then((x) => live && setItems(x));
    return () => {
      live = false;
    };
  }, [connected]);

  const q = query.trim().toLowerCase();
  const shown = items?.filter((i) => !q || `${i.name} ${i.description} ${i.category}`.toLowerCase().includes(q));

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      <PageHeader title="Integrations" description="Connect the systems your agents work with." />
      <div className="relative mt-6 max-w-md">
        <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted" aria-hidden="true" />
        <Input
          type="search"
          aria-label="Search integrations"
          placeholder="Search integrations"
          className="pl-9"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>
      <div className="mt-6">
        {!shown ? (
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3" aria-busy="true">
            {Array.from({ length: 6 }, (_, n) => (
              <Skeleton key={n} className="h-36 rounded-card" />
            ))}
          </div>
        ) : shown.length === 0 ? (
          <EmptyState icon={Search} title="No integrations found" body="Try a different search." />
        ) : (
          <ul className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {shown.map((i) => (
              <IntegrationCard key={i.id} integration={i} onConnect={connectIntegration} />
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
