"use client";

import { useEffect, useState } from "react";
import { Plug, Plus } from "lucide-react";
import { addTool, listTools, setToolConnected, type Tool } from "@/lib/data";
import { useStudio } from "@/lib/store";
import { useAgent } from "@/components/studio/agent-context";
import { EmptyState } from "@/components/studio/empty-state";
import { ToolCatalogSheet } from "@/components/studio/tool-catalog-sheet";
import { ToolRow } from "@/components/studio/tool-row";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

export default function Page() {
  const { id } = useAgent();
  const [tools, setTools] = useState<Tool[] | null>(null);
  const [adding, setAdding] = useState(false);
  const added = useStudio((s) => s.addedTools);
  const overrides = useStudio((s) => s.toolOverrides);

  useEffect(() => {
    let live = true;
    listTools(id).then((x) => live && setTools(x));
    return () => {
      live = false;
    };
  }, [id, added, overrides]);

  const addButton = (
    <Button onClick={() => setAdding(true)}>
      <Plus aria-hidden="true" /> Add tool
    </Button>
  );

  return (
    <section aria-labelledby="tools-h" className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-3">
        <h2 id="tools-h" className="text-xl font-semibold text-text">Tools</h2>
        {tools && tools.length > 0 ? addButton : null}
      </div>
      {!tools ? (
        <div aria-busy="true" className="flex flex-col gap-3">
          {[0, 1, 2].map((n) => <Skeleton key={n} className="h-[88px] rounded-card" />)}
        </div>
      ) : tools.length === 0 ? (
        <EmptyState
          icon={Plug}
          title="Connect a tool"
          body="Tools let the agent look things up and take actions in other systems."
          action={addButton}
        />
      ) : (
        <ul aria-label="Connected tools" className="divide-y divide-border rounded-card border border-border bg-surface">
          {tools.map((t) => <ToolRow key={t.id} tool={t} onSetConnected={(tid, on) => void setToolConnected(tid, on)} />)}
        </ul>
      )}
      <ToolCatalogSheet
        open={adding}
        onOpenChange={setAdding}
        connectedNames={(tools ?? []).map((t) => t.name)}
        onAdd={async (cid, secret) => void (await addTool(id, cid, secret))}
      />
    </section>
  );
}
