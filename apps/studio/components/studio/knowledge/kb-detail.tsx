"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { CloudOff, FileText, MoreHorizontal, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { initials } from "@/lib/roster";
import {
  listDocuments,
  searchBase,
  updateBase,
  uploadDocuments,
  type KnowledgeBase,
  type KnowledgeDocument,
} from "@/lib/knowledge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { adminOnlyNote, canShare, collectionMeta, NO_READER_HINT, plural, READ_ONLY_NOTE, sharedBy } from "./collections";
import { CollectionShare } from "./collection-share";
import { DocumentTable } from "./document-table";
import { EditorsPanel } from "./editors-panel";
import { TrySearch } from "./try-search";
import { UploadZone } from "./upload-zone";
import { useDocumentPolling } from "./use-document-polling";

/** Small initials for each agent that reads the collection; the names are read out. */
function Readers({ kb }: { kb: KnowledgeBase }) {
  const readers = kb.read_by ?? [];
  if (readers.length === 0) return <span className="text-warning">{NO_READER_HINT}</span>;
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <span>Read by</span>
      <span className="sr-only">{readers.map((r) => r.name).join(", ")}</span>
      <span aria-hidden="true" className="flex -space-x-1.5">
        {readers.map((r) => (
          <span
            key={r.agent_id}
            title={r.name}
            className="grid size-[22px] place-items-center rounded-full bg-primary-soft text-[10px] font-bold text-primary-ink ring-2 ring-surface"
          >
            {initials(r.name)}
          </span>
        ))}
      </span>
    </span>
  );
}

/** The selected collection: its documents and upload, then "Try a search". What shows follows the
 *  person's access: readers get the documents and search only; an admin outside the department
 *  gets the name, editors and delete, never the documents. */
export function KbDetail({
  kb,
  onKbChange,
  onDocuments,
  onRename,
  onDelete,
}: {
  kb: KnowledgeBase;
  onKbChange: (kb: KnowledgeBase) => void;
  /** Called with each fresh document list, so the collection list's count follows. */
  onDocuments: (docs: KnowledgeDocument[]) => void;
  onRename: () => void;
  onDelete: () => void;
}) {
  const kbId = kb.id;
  const readable = kb.can_read;
  const canEdit = readable && kb.access !== "use";
  const canManage = kb.access === "manage";
  const [docs, setDocs] = useState<KnowledgeDocument[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const reportDocs = useRef(onDocuments);
  useEffect(() => {
    reportDocs.current = onDocuments;
  });

  // Only the newest response is applied (switching collections fast), and nothing after unmount.
  const seq = useRef(0);
  const inflight = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const apply = useCallback((d: KnowledgeDocument[]) => {
    setDocs(d);
    reportDocs.current(d);
  }, []);

  useEffect(() => {
    if (!readable) return;
    const mine = ++seq.current;
    listDocuments(kbId).then(
      (d) => {
        if (mounted.current && mine === seq.current) apply(d);
      },
      () => {
        if (mounted.current && mine === seq.current) setFailed(true);
      },
    );
  }, [kbId, attempt, apply, readable]);

  const refresh = useCallback(() => {
    const mine = ++seq.current;
    inflight.current = true;
    listDocuments(kbId)
      .then(
        (d) => {
          if (mounted.current && mine === seq.current) apply(d);
        },
        () => {},
      )
      .finally(() => {
        if (mine === seq.current) inflight.current = false;
      });
  }, [kbId, apply]);
  const poll = useCallback(() => {
    if (!inflight.current) refresh();
  }, [refresh]);
  useDocumentPolling(docs, poll);

  const [graphBusy, setGraphBusy] = useState(false);
  async function toggleGraph(on: boolean) {
    if (graphBusy) return;
    setGraphBusy(true);
    onKbChange({ ...kb, graph_enabled: on });
    try {
      await updateBase(kb.id, { graph_enabled: on });
    } catch (err) {
      onKbChange({ ...kb, graph_enabled: !on });
      toast(errorMessage(err));
    } finally {
      if (mounted.current) setGraphBusy(false);
    }
  }

  const names = (docs ?? []).filter((d) => !d.job).map((d) => d.filename);
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <section aria-labelledby="kb-name" className="rounded-card border border-border bg-surface p-4 sm:p-5">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 id="kb-name" className="truncate text-xl font-semibold tracking-tight text-text">
              {kb.name}
            </h2>
            <p className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[13px] text-muted">
              {kb.owner_email ? <span>{sharedBy(kb.owner_email)}</span> : null}
              {kb.owner_email ? <span aria-hidden="true">·</span> : null}
              {!readable ? <span>{plural(kb.document_count, "document")}</span> : null}
              {docs ? <span>{collectionMeta(docs)}</span> : null}
              {docs || !readable ? <span aria-hidden="true">·</span> : null}
              <Readers kb={kb} />
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {canEdit ? (
              <Button variant="tertiary" size="sm" onClick={onRename}>
                Rename
              </Button>
            ) : null}
            {canManage ? (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button variant="tertiary" size="icon" aria-label={`More for ${kb.name}`} className="size-8 text-muted">
                    <MoreHorizontal />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem variant="destructive" onSelect={onDelete}>
                    <Trash2 aria-hidden="true" /> Delete collection
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            ) : null}
          </div>
        </div>

        {!readable ? (
          <p className="mt-4 text-[14px] text-muted">{adminOnlyNote(kb.department?.name ?? "this department")}</p>
        ) : (
          <div className="mt-4 flex flex-col gap-4">
            {canEdit ? null : <p className="text-[14px] text-muted">{READ_ONLY_NOTE}</p>}
            {failed ? (
              <div className="flex flex-col items-start gap-2 rounded-card border border-dashed border-border px-4 py-6">
                <p className="flex items-center gap-2 text-[15px] text-text">
                  <CloudOff className="size-4 text-muted" aria-hidden="true" /> Can&apos;t load these documents.
                </p>
                <Button
                  size="sm"
                  onClick={() => {
                    setFailed(false);
                    setAttempt((n) => n + 1);
                  }}
                >
                  Retry
                </Button>
              </div>
            ) : !docs ? (
              <Skeleton className="h-32 rounded-card" />
            ) : docs.length === 0 ? (
              <p className="flex items-center gap-2 text-[14px] text-muted">
                <FileText className="size-4" aria-hidden="true" />{" "}
                {canEdit ? "No documents yet. Add files below and Zerolag reads them for your agents." : "No documents yet."}
              </p>
            ) : (
              <DocumentTable
                documents={docs}
                onChanged={refresh}
                kbId={kb.id}
                caption={`Documents in ${kb.name}`}
                readOnly={!canEdit}
              />
            )}
            {canEdit ? (
              <>
                <UploadZone
                  upload={(files, onProgress) => uploadDocuments(kb.id, files, onProgress)}
                  existing={names.length}
                  existingNames={names}
                  onUploaded={refresh}
                />
                <div className="flex items-start gap-3">
                  <Switch
                    id="kb-graph"
                    size="sm"
                    checked={kb.graph_enabled}
                    disabled={graphBusy}
                    onCheckedChange={(on) => void toggleGraph(on)}
                    aria-describedby="kb-graph-help"
                    className="mt-0.5"
                  />
                  <div>
                    <label htmlFor="kb-graph" className="block text-[14px] font-medium text-text">
                      Connect facts across documents (graph)
                    </label>
                    <p id="kb-graph-help" className="text-[13px] text-muted">
                      Helps with questions that need several documents, but costs more each time you add one. Off by default.
                    </p>
                  </div>
                </div>
              </>
            ) : null}
          </div>
        )}
      </section>

      {canManage ? <EditorsPanel key={`editors-${kb.id}`} kb={kb} /> : null}
      {canShare(kb) ? <CollectionShare key={`share-${kb.id}`} kb={kb} /> : null}

      {readable ? (
        <section className="rounded-card border border-border bg-surface p-4 sm:p-5">
          <TrySearch
            key={kb.id}
            title="Try a search"
            description="See exactly what an agent would find in this collection."
            search={(q) => searchBase(kb.id, q)}
            hasReady={docs ? docs.some((d) => !d.job && d.status === "ready") : undefined}
          />
        </section>
      ) : null}
    </div>
  );
}
