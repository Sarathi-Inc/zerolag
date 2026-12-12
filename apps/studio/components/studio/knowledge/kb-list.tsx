"use client";

import { useEffect, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { BookOpen, CloudOff, Plus } from "lucide-react";
import { createBase, listBases, updateBase, type KnowledgeBase, type KnowledgeDocument } from "@/lib/knowledge";
import { PageHeader } from "@/components/studio/page-header";
import { EmptyState } from "@/components/studio/empty-state";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";
import { DeleteDialog, NameDialog } from "./collection-dialogs";
import { documentCount, readersLine, selectedBase } from "./collections";
import { CompanyTerms } from "./company-terms";
import { KbDetail } from "./kb-detail";

export { deleteWarning } from "./collection-dialogs";

const byName = (a: KnowledgeBase, b: KnowledgeBase) => a.name.localeCompare(b.name);

function CollectionList({
  bases,
  selected,
  onSelect,
  onNew,
}: {
  bases: KnowledgeBase[];
  selected: string | null;
  onSelect: (id: string) => void;
  onNew: () => void;
}) {
  return (
    <section
      aria-labelledby="kb-cols-h"
      className="flex flex-col gap-0.5 rounded-card border border-border bg-surface p-2.5 min-[900px]:sticky min-[900px]:top-6"
    >
      <h2 id="kb-cols-h" className="px-2.5 pt-1.5 pb-2 font-mono text-[11.5px] font-bold tracking-[0.08em] text-ink-3 uppercase">
        Collections
      </h2>
      <ul className="flex flex-col gap-0.5">
        {bases.map((kb) => {
          const current = kb.id === selected;
          const unread = (kb.read_by ?? []).length === 0;
          return (
            <li key={kb.id}>
              <button
                type="button"
                aria-current={current ? "true" : undefined}
                onClick={() => onSelect(kb.id)}
                className={cn(
                  "grid w-full grid-cols-[minmax(0,1fr)_auto] gap-x-2.5 gap-y-0.5 rounded-input px-2.5 py-2 text-left transition-colors duration-150 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none",
                  current && "bg-surface-muted",
                )}
              >
                <b className="truncate text-[14px] font-semibold text-text">{kb.name}</b>
                <span className="self-center font-mono text-[11.5px] text-ink-3">
                  <span className="sr-only">Documents: </span>
                  {kb.document_count}
                </span>
                <small className={cn("col-span-2 truncate text-[12px]", unread ? "text-warning" : "text-ink-3")}>
                  {readersLine(kb)}
                </small>
              </button>
            </li>
          );
        })}
      </ul>
      <button
        type="button"
        onClick={onNew}
        className="mt-1.5 flex items-center gap-2 border-t border-border px-2.5 pt-3 pb-2 text-[13px] font-semibold text-muted transition-colors hover:text-text focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
      >
        <Plus className="size-4" aria-hidden="true" /> New collection
      </button>
    </section>
  );
}

/** Knowledge: collections on the left, the selected one on the right (`?kb=<id>`), company terms below. */
export function KbList() {
  const router = useRouter();
  const pathname = usePathname();
  const wanted = useSearchParams().get("kb");
  const [bases, setBases] = useState<KnowledgeBase[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [creating, setCreating] = useState(false);
  const [renaming, setRenaming] = useState<KnowledgeBase | null>(null);
  const [deleting, setDeleting] = useState<KnowledgeBase | null>(null);

  useEffect(() => {
    let live = true;
    listBases().then(
      (b) => live && setBases([...b].sort(byName)),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [attempt]);

  const selected = bases ? selectedBase(bases, wanted) : null;
  const kb = bases?.find((b) => b.id === selected) ?? null;
  const select = (id: string | null) =>
    router.replace(id ? `${pathname}?kb=${encodeURIComponent(id)}` : pathname, { scroll: false });
  const patch = (id: string, change: Partial<KnowledgeBase>) =>
    setBases((prev) => (prev ?? []).map((b) => (b.id === id ? { ...b, ...change } : b)).sort(byName));
  const onDocuments = (docs: KnowledgeDocument[]) => {
    if (selected) patch(selected, { document_count: documentCount(docs) });
  };

  const newButton = (
    <Button onClick={() => setCreating(true)}>
      <Plus aria-hidden="true" /> New collection
    </Button>
  );

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      <PageHeader
        title="Knowledge"
        description="Your company's documents, in collections. Agents read them while they work; each agent's Role or Setup says which collections it reads."
      />
      <div className="mt-8">
        {failed ? (
          <EmptyState
            icon={CloudOff}
            title="Can't load your knowledge"
            body="Check your connection and try again."
            action={
              <Button
                onClick={() => {
                  setFailed(false);
                  setAttempt((n) => n + 1);
                }}
              >
                Retry
              </Button>
            }
          />
        ) : !bases ? (
          <Skeleton className="h-60 rounded-card" />
        ) : bases.length === 0 || !kb ? (
          <EmptyState
            icon={BookOpen}
            title="No collections yet"
            body="Add your company's documents once, in a collection, and let any agent read them."
            action={newButton}
          />
        ) : (
          <div className="grid items-start gap-5 min-[900px]:grid-cols-[260px_minmax(0,1fr)]">
            <CollectionList bases={bases} selected={selected} onSelect={select} onNew={() => setCreating(true)} />
            <KbDetail
              key={kb.id}
              kb={kb}
              onKbChange={(next) => patch(next.id, next)}
              onDocuments={onDocuments}
              onRename={() => setRenaming(kb)}
              onDelete={() => setDeleting(kb)}
            />
          </div>
        )}
      </div>

      <CompanyTerms />

      <NameDialog
        open={creating}
        onOpenChange={setCreating}
        title="New collection"
        description="Give it a name people will recognise. You can add documents next."
        initial=""
        submitLabel="Create"
        onSubmit={async (name) => {
          const created = await createBase(name);
          setBases((prev) => [...(prev ?? []), created].sort(byName));
          select(created.id);
        }}
      />
      <NameDialog
        open={renaming !== null}
        onOpenChange={(o) => !o && setRenaming(null)}
        title="Rename collection"
        description="Agents keep reading it under the new name."
        initial={renaming?.name ?? ""}
        submitLabel="Save"
        onSubmit={async (name) => {
          if (!renaming) return;
          const updated = await updateBase(renaming.id, { name });
          patch(updated.id, { name: updated.name });
        }}
      />
      <DeleteDialog
        kb={deleting}
        onClose={() => setDeleting(null)}
        onDeleted={(id) => {
          const rest = (bases ?? []).filter((b) => b.id !== id);
          setBases(rest);
          select(rest[0]?.id ?? null);
        }}
      />
    </div>
  );
}
