"use client";

import { useCallback, useEffect, useState } from "react";
import { errorMessage } from "@/lib/api";
import { getMemorySettings, getSharedMemories, listMemories, type SharedMemory, type MemoryList as Listing, type MemorySettings } from "@/lib/memory";
import { PageHeader } from "@/components/studio/page-header";
import { MemoryList } from "@/components/studio/memory/memory-list";
import { MemorySettingsView } from "@/components/studio/memory/memory-settings";
import { Skeleton } from "@/components/ui/skeleton";

export default function Page() {
  const [list, setList] = useState<Listing | null>(null);
  const [settings, setSettings] = useState<MemorySettings | null>(null);
  const [shared, setShared] = useState<SharedMemory[]>([]);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    listMemories().then(setList, (e) => setError(errorMessage(e, "Memory couldn't load. Try again.")));
    getSharedMemories().then(setShared, () => {});
  }, []);
  useEffect(() => {
    load();
    getMemorySettings().then(
      (m) => setSettings({ memory_enabled: m.memory_enabled, memory_sensitive: m.memory_sensitive }),
      () => {},
    );
  }, [load]);

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      <PageHeader
        title="Memory"
        description="What Zerolag has learned about you and how you like things done. Delegate and your AI employees use it. Change or delete any of it here."
      />
      <div className="mt-8 grid items-start gap-8 min-[1120px]:grid-cols-[minmax(0,1fr)_320px]">
        <div className="min-w-0">
          {error ? (
            <p role="alert" className="text-[15px] text-danger">
              {error}
            </p>
          ) : list ? (
            <MemoryList memories={list.memories} count={list.count_active} shared={shared} onChanged={load} />
          ) : (
            <Skeleton className="h-60 rounded-card" />
          )}
        </div>
        <aside
          aria-label="Memory settings"
          className="grid gap-3.5 min-[720px]:grid-cols-2 min-[1120px]:sticky min-[1120px]:top-6 min-[1120px]:grid-cols-1"
        >
          {settings ? <MemorySettingsView settings={settings} onChanged={setSettings} onDeleted={load} /> : null}
        </aside>
      </div>
    </div>
  );
}
