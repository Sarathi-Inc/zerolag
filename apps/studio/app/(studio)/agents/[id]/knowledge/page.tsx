"use client";

import { useCallback, useEffect, useState } from "react";
import { BookOpen, Plus } from "lucide-react";
import {
  addSource,
  getRetrieval,
  listSources,
  removeSource,
  resyncSource,
  saveRetrieval,
  type KnowledgeSource,
  type RetrievalSettings,
} from "@/lib/data";
import { useStudio } from "@/lib/store";
import { useAgent } from "@/components/studio/agent-context";
import { AddSourceDialog } from "@/components/studio/add-source-dialog";
import { EmptyState } from "@/components/studio/empty-state";
import { SourceRow } from "@/components/studio/source-row";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";

const TOP_K = ["3", "5", "8", "10"];

export default function Page() {
  const { id } = useAgent();
  const [sources, setSources] = useState<KnowledgeSource[] | null>(null);
  const [retrieval, setRetrieval] = useState<RetrievalSettings | null>(null);
  const [adding, setAdding] = useState(false);
  const added = useStudio((s) => s.addedSources);
  const removed = useStudio((s) => s.removedSourceIds);
  const overrides = useStudio((s) => s.sourceOverrides);

  useEffect(() => {
    let live = true;
    listSources(id).then((x) => live && setSources(x));
    return () => {
      live = false;
    };
  }, [id, added, removed, overrides]);

  useEffect(() => {
    let live = true;
    getRetrieval(id).then((r) => live && setRetrieval(r));
    return () => {
      live = false;
    };
  }, [id]);

  const change = useCallback(
    (patch: Partial<RetrievalSettings>) => {
      setRetrieval((cur) => {
        if (!cur) return cur;
        const next = { ...cur, ...patch };
        saveRetrieval(id, next);
        return next;
      });
    },
    [id],
  );

  const addButton = (
    <Button onClick={() => setAdding(true)}>
      <Plus aria-hidden="true" /> Add source
    </Button>
  );

  return (
    <div className="flex flex-col gap-8">
      <section aria-labelledby="sources-h" className="flex flex-col gap-4">
        <div className="flex items-center justify-between gap-3">
          <h2 id="sources-h" className="text-xl font-semibold text-text">Knowledge sources</h2>
          {sources && sources.length > 0 ? addButton : null}
        </div>
        {!sources ? (
          <div aria-busy="true" className="flex flex-col gap-3">
            {[0, 1, 2].map((n) => <Skeleton key={n} className="h-[74px] rounded-card" />)}
          </div>
        ) : sources.length === 0 ? (
          <EmptyState
            icon={BookOpen}
            title="Connect a knowledge source"
            body="Add files or a website so the agent can answer from your own information."
            action={addButton}
          />
        ) : (
          <ul aria-label="Knowledge sources" className="divide-y divide-border rounded-card border border-border bg-surface">
            {sources.map((s) => (
              <SourceRow key={s.id} source={s} onResync={resyncSource} onRemove={(sid) => removeSource(id, sid)} />
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="retrieval-h" className="flex flex-col gap-4">
        <h2 id="retrieval-h" className="text-xl font-semibold text-text">Retrieval</h2>
        <div className="divide-y divide-border rounded-card border border-border bg-surface">
          <div className="flex items-center justify-between gap-4 p-4">
            <div className="min-w-0">
              <p className="text-[15px] font-medium text-text">Show citations</p>
              <p className="text-[13px] text-muted">Answers point to the source they came from.</p>
            </div>
            <Switch
              aria-label="Show citations"
              disabled={!retrieval}
              checked={retrieval?.citations ?? true}
              onCheckedChange={(citations) => change({ citations })}
            />
          </div>
          <div className="flex items-center justify-between gap-4 p-4">
            <div className="min-w-0">
              <p className="text-[15px] font-medium text-text">Results per answer</p>
              <p className="text-[13px] text-muted">How many passages the agent reads before it replies.</p>
            </div>
            <Select value={String(retrieval?.topK ?? 5)} onValueChange={(v) => change({ topK: Number(v) })} disabled={!retrieval}>
              <SelectTrigger aria-label="Results per answer" className="w-20">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {TOP_K.map((k) => <SelectItem key={k} value={k}>{k}</SelectItem>)}
              </SelectContent>
            </Select>
          </div>
        </div>
      </section>

      <AddSourceDialog open={adding} onOpenChange={setAdding} onAdd={(input) => void addSource(id, input)} />
    </div>
  );
}
