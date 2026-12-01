"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { BookOpen, CloudOff } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  agentKnowledge,
  searchAgent,
  setConnection,
  setDocumentSwitch,
  uploadAgentDocuments,
  type AgentKnowledge as Data,
  type ChecklistDocument,
} from "@/lib/knowledge";
import { EmptyState } from "@/components/studio/empty-state";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Checklist } from "./checklist";
import { optimistic, summarize, summaryLine, withConnection, withDocument } from "./checklist-math";
import { DocumentTable } from "./document-table";
import { TrySearch } from "./try-search";
import { UploadZone } from "./upload-zone";
import { useDocumentPolling } from "./use-document-polling";

export function AgentKnowledge() {
  const { id } = useParams<{ id: string }>();
  const [data, setData] = useState<Data | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const latest = useRef<Data | null>(null);
  const [tryKey, setTryKey] = useState(0);

  const put = useCallback((v: Data | null) => {
    latest.current = v;
    setData(v);
  }, []);

  useEffect(() => {
    let live = true;
    agentKnowledge(id).then(
      (d) => live && put(d),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [id, attempt, put]);

  const refresh = useCallback(() => {
    agentKnowledge(id).then(put, () => {});
  }, [id, put]);
  const allDocs = data ? [...(data.own?.documents ?? []), ...data.connected.flatMap((c) => c.documents)] : null;
  useDocumentPolling(allDocs, refresh);

  /** Switches change what "Try it" finds, so a change clears the old answer (new key remounts it). */
  async function change(next: (v: Data) => Data, call: () => Promise<unknown>) {
    await optimistic<Data | null>(
      () => latest.current,
      put,
      (v) => (v ? next(v) : v),
      call,
      (err) => toast(errorMessage(err)),
    );
    setTryKey((n) => n + 1);
  }

  const onDocument = (d: ChecklistDocument, on: boolean) =>
    change((v) => withDocument(v, d.id, on), () => setDocumentSwitch(id, d.id, on));
  const onBase = (kbId: string, on: boolean) =>
    change((v) => withConnection(v, kbId, on), () => setConnection(id, kbId, on));
  async function onConnect(kbId: string) {
    try {
      await setConnection(id, kbId, true);
    } catch (err) {
      toast(errorMessage(err));
    }
    refresh();
    setTryKey((n) => n + 1);
  }

  if (failed) {
    return (
      <EmptyState
        icon={CloudOff}
        title="Can't load this agent's knowledge"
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
    );
  }
  if (!data) {
    return (
      <div aria-busy="true" className="flex flex-col gap-4">
        <h2 className="sr-only">Knowledge</h2>
        <Skeleton className="h-24 rounded-card" />
        <Skeleton className="h-40 rounded-card" />
      </div>
    );
  }

  const own = data.own?.documents ?? [];
  const names = own.filter((d) => !d.job).map((d) => d.filename);
  const nothing = own.length === 0 && data.connected.length === 0;
  const summary = summarize(data);

  return (
    <div className="flex flex-col gap-8">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <p aria-live="polite" className="text-[15px] font-medium text-text">
          {summaryLine(summary)}
        </p>
        <Button asChild>
          <Link href={`/agents/${id}/test`}>Test with these documents</Link>
        </Button>
      </div>

      {nothing ? (
        <EmptyState
          icon={BookOpen}
          title="This agent has no knowledge yet"
          body="Upload documents here for this agent alone, or add company knowledge shared with your other agents. Use the sections below."
        />
      ) : null}

      <section aria-labelledby="own-docs-title" className="flex flex-col gap-3">
        <h2 id="own-docs-title" className="text-xl font-semibold text-text">
          This agent&apos;s documents
        </h2>
        <UploadZone
          upload={(files, onProgress) => uploadAgentDocuments(id, files, onProgress)}
          existing={names.length}
          existingNames={names}
          onUploaded={refresh}
        />
        {own.length > 0 ? (
          <DocumentTable
            documents={own}
            onChanged={refresh}
            toggle={{
              isOn: (d) => (d as ChecklistDocument).enabled,
              onChange: (d, on) => void onDocument(d as ChecklistDocument, on),
            }}
          />
        ) : null}
      </section>

      <Checklist
        connected={data.connected}
        available={data.available}
        onBase={(k, on) => void onBase(k, on)}
        onDocument={(d, on) => void onDocument(d, on)}
        onConnect={(k) => void onConnect(k)}
      />

      <TrySearch key={tryKey} search={(q) => searchAgent(id, q)} />
    </div>
  );
}
