"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowLeft, CloudOff, FileText, Pencil } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  listBases,
  listDocuments,
  searchBase,
  updateBase,
  uploadDocuments,
  type KnowledgeBase,
  type KnowledgeDocument,
} from "@/lib/knowledge";
import { EmptyState } from "@/components/studio/empty-state";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { DocumentTable } from "./document-table";
import { TrySearch } from "./try-search";
import { UploadZone } from "./upload-zone";
import { useDocumentPolling } from "./use-document-polling";

function NameEditor({ kb, onSaved }: { kb: KnowledgeBase; onSaved: (name: string) => void }) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(kb.name);
  const [busy, setBusy] = useState(false);

  async function save() {
    const next = name.trim();
    if (!next || next === kb.name) {
      setName(kb.name);
      setEditing(false);
      return;
    }
    setBusy(true);
    try {
      const updated = await updateBase(kb.id, { name: next });
      onSaved(updated.name);
      setEditing(false);
    } catch (err) {
      toast(errorMessage(err));
      setName(kb.name);
      setEditing(false);
    } finally {
      setBusy(false);
    }
  }

  if (editing) {
    return (
      <Input
        autoFocus
        aria-label="Knowledge base name"
        value={name}
        maxLength={120}
        disabled={busy}
        className="h-11 max-w-md text-xl font-semibold"
        onChange={(e) => setName(e.target.value)}
        onBlur={() => void save()}
        onKeyDown={(e) => {
          if (e.key === "Enter") void save();
          if (e.key === "Escape") {
            setName(kb.name);
            setEditing(false);
          }
        }}
      />
    );
  }
  return (
    <div className="flex min-w-0 items-center gap-1">
      <h1 className="truncate text-[28px] leading-tight font-semibold text-text md:text-4xl">{kb.name}</h1>
      <Button
        variant="tertiary"
        size="icon"
        className="size-8 shrink-0 text-muted"
        aria-label="Rename knowledge base"
        onClick={() => {
          setName(kb.name);
          setEditing(true);
        }}
      >
        <Pencil />
      </Button>
    </div>
  );
}

export function KbDetail() {
  const { kbId } = useParams<{ kbId: string }>();
  const [kb, setKb] = useState<KnowledgeBase | null | undefined>(undefined);
  const [docs, setDocs] = useState<KnowledgeDocument[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    Promise.all([listBases(), listDocuments(kbId)]).then(
      ([bases, d]) => {
        if (!live) return;
        setKb(bases.find((b) => b.id === kbId) ?? null);
        setDocs(d);
      },
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [kbId, attempt]);

  // Only the newest response is applied, and nothing is set after unmount.
  const seq = useRef(0);
  const inflight = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const refresh = useCallback(() => {
    const mine = ++seq.current;
    inflight.current = true;
    listDocuments(kbId).then(
      (d) => {
        if (mounted.current && mine === seq.current) setDocs(d);
      },
      () => {},
    ).finally(() => {
      if (mine === seq.current) inflight.current = false;
    });
  }, [kbId]);
  const poll = useCallback(() => {
    if (!inflight.current) refresh();
  }, [refresh]);
  useDocumentPolling(docs, poll);
  const [graphBusy, setGraphBusy] = useState(false);

  async function toggleGraph(on: boolean) {
    if (!kb || graphBusy) return;
    setGraphBusy(true);
    setKb({ ...kb, graph_enabled: on });
    try {
      await updateBase(kb.id, { graph_enabled: on });
    } catch (err) {
      setKb((k) => (k ? { ...k, graph_enabled: !on } : k));
      toast(errorMessage(err));
    } finally {
      if (mounted.current) setGraphBusy(false);
    }
  }

  const back = (
    <Link href="/knowledge" className="inline-flex items-center gap-1 text-[13px] text-muted hover:text-text">
      <ArrowLeft className="size-3.5" aria-hidden="true" /> Knowledge
    </Link>
  );

  if (failed || kb === null) {
    return (
      <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
        {back}
        <div className="mt-4">
          <EmptyState
            icon={CloudOff}
            title={kb === null ? "That knowledge base isn't here" : "Can't load this knowledge base"}
            body={kb === null ? "It may have been deleted." : "Check your connection and try again."}
            action={
              kb === null ? (
                <Button asChild>
                  <Link href="/knowledge">Back to Knowledge</Link>
                </Button>
              ) : (
                <Button
                  onClick={() => {
                    setFailed(false);
                    setAttempt((n) => n + 1);
                  }}
                >
                  Retry
                </Button>
              )
            }
          />
        </div>
      </div>
    );
  }
  if (!kb || !docs) {
    return (
      <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
        <Skeleton className="h-40 rounded-card" />
      </div>
    );
  }

  const names = docs.filter((d) => !d.job).map((d) => d.filename);
  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      {back}
      <header className="mt-2 flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <NameEditor kb={kb} onSaved={(name) => setKb((k) => (k ? { ...k, name } : k))} />
        <div className="flex max-w-sm items-start gap-3">
          <Switch
            id="kb-graph"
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
      </header>

      <div className="mt-6 flex flex-col gap-8">
        <UploadZone
          upload={(files, onProgress) => uploadDocuments(kb.id, files, onProgress)}
          existing={names.length}
          existingNames={names}
          onUploaded={refresh}
        />
        {docs.length === 0 ? (
          <EmptyState
            icon={FileText}
            title="No documents yet"
            body="Add files above. Zerolag reads them and keeps them ready for your agents."
          />
        ) : (
          <DocumentTable documents={docs} onChanged={refresh} kbId={kb.id} />
        )}
        <TrySearch
          search={(q) => searchBase(kb.id, q)}
          hasReady={docs.some((d) => !d.job && d.status === "ready")}
        />
      </div>
    </div>
  );
}
