"use client";

import { useCallback, useEffect, useState } from "react";
import { errorMessage } from "@/lib/api";
import { getMemorySettings, listMemories, type MemoryList as Listing, type MemorySettings } from "@/lib/memory";
import { PageHeader } from "@/components/studio/page-header";
import { MemoryList } from "@/components/studio/memory/memory-list";
import { MemorySettingsView } from "@/components/studio/memory/memory-settings";

export default function Page() {
  const [list, setList] = useState<Listing | null>(null);
  const [settings, setSettings] = useState<MemorySettings | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    listMemories().then(setList, (e) => setError(errorMessage(e, "Memory couldn't load — try again.")));
  }, []);
  useEffect(() => {
    load();
    getMemorySettings().then(
      (m) => setSettings({ memory_enabled: m.memory_enabled, memory_sensitive: m.memory_sensitive }),
      () => {},
    );
  }, [load]);

  return (
    <div className="mx-auto flex w-full max-w-[760px] flex-col gap-8">
      <PageHeader title="Memory" description="What Zerolag remembers about you, so agents don't have to ask twice." />
      {error ? (
        <p role="alert" className="text-[15px] text-danger">
          {error}
        </p>
      ) : null}
      {list ? <MemoryList memories={list.memories} count={list.count_active} onChanged={load} /> : error ? null : <p className="text-[15px] text-muted">Loading…</p>}
      {settings ? <MemorySettingsView settings={settings} onChanged={setSettings} onDeleted={load} /> : null}
    </div>
  );
}
