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
import { InFlight, optimistic, summarize, summaryLine, withConnection, withDocument } from "./checklist-math";
import { DocumentTable } from "./document-table";
import { TrySearch } from "./try-search";
import { UploadZone } from "./upload-zone";
import { useDocumentPolling } from "./use-document-polling";
import { OWNER_ONLY_KNOWLEDGE } from "@/components/studio/owner-only";

/** An agent's own documents, the company knowledge it reads (with their switches) and "Try it".
 *  `level` is its headings' level: 3 under Setup's "Knowledge it reads" h2. */
export function AgentKnowledge({ level = 2, readOnly = false }: { level?: 2 | 3; readOnly?: boolean } = {}) {
  const Heading = level === 3 ? "h3" : "h2";
  const { id } = useParams<{ id: string }>();
  const [data, setData] = useState<Data | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const latest = useRef<Data | null>(null);
  const [tryKey, setTryKey] = useState(0);
  const flight = useRef(new InFlight());
  const [, setPendingTick] = useState(0);

  const put = useCallback((v: Data | null) => {
    latest.current = v;
    setData(v);
  }, []);

  useEffect(() => {
    let live = true;
    agentKnowledge(id).then(
      (d) => live && !flight.current.busy && put(d),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [id, attempt, put]);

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
    if (flight.current.busy) return;
    const mine = ++seq.current;
    inflight.current = true;
    // A reply that lands while a switch request is pending would undo the switch, so drop it.
    agentKnowledge(id)
      .then(
        (d) => {
          if (mounted.current && mine === seq.current && !flight.current.busy) put(d);
        },
        () => {},
      )
      .finally(() => {
        if (mine === seq.current) inflight.current = false;
      });
  }, [id, put]);
  const poll = useCallback(() => {
    if (!inflight.current) refresh();
  }, [refresh]);
  const allDocs = data ? [...(data.own?.documents ?? []), ...data.connected.flatMap((c) => c.documents)] : null;
  useDocumentPolling(allDocs, poll);

  /** A switch's change shows at once; only that field is undone on error. Its switch waits for the server. */
  async function change(key: string, apply: (v: Data) => Data, revert: (v: Data) => Data, call: () => Promise<unknown>) {
    if (!flight.current.start(key)) return;
    setPendingTick((n) => n + 1);
    const ok = await optimistic<Data | null>(
      () => latest.current,
      put,
      (v) => (v ? apply(v) : v),
      (v) => (v ? revert(v) : v),
      call,
      (err) => toast(errorMessage(err)),
    );
    flight.current.end(key);
    setPendingTick((n) => n + 1);
    // What "Try it" finds has changed, so clear the old answer (a new key remounts it).
    if (ok) setTryKey((n) => n + 1);
  }

  const onDocument = (d: ChecklistDocument, on: boolean) =>
    change(`doc:${d.id}`, (v) => withDocument(v, d.id, on), (v) => withDocument(v, d.id, !on), () =>
      setDocumentSwitch(id, d.id, on));
  const onBase = (kbId: string, on: boolean) =>
    change(`kb:${kbId}`, (v) => withConnection(v, kbId, on), (v) => withConnection(v, kbId, !on), () =>
      setConnection(id, kbId, on));
  const pending = (key: string) => flight.current.has(key);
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
        {level === 2 ? <h2 className="sr-only">Knowledge</h2> : null}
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
          <Link href={`/agents/${id}/try`}>Try it with these documents</Link>
        </Button>
      </div>

      {nothing ? (
        <EmptyState
          icon={BookOpen}
          title="This agent has no knowledge yet"
          body={
            readOnly
              ? OWNER_ONLY_KNOWLEDGE
              : "Upload documents here for this agent alone, or add company collections shared with your other agents. Use the sections below."
          }
        />
      ) : null}

      <section aria-labelledby="own-docs-title" className="flex flex-col gap-3">
        <Heading id="own-docs-title" className="text-xl font-semibold text-text">
          This agent&apos;s documents
        </Heading>
        {readOnly ? (
          <p className="text-[13px] text-muted">{OWNER_ONLY_KNOWLEDGE}</p>
        ) : (
          <UploadZone
            upload={(files, onProgress) => uploadAgentDocuments(id, files, onProgress)}
            existing={names.length}
            existingNames={names}
            onUploaded={refresh}
          />
        )}
        {own.length > 0 ? (
          <DocumentTable
            documents={own}
            onChanged={refresh}
            kbId={data.own?.id}
            caption="This agent's documents"
            readOnly={readOnly}
            toggle={readOnly ? undefined : {
              isPending: (d) => pending(`doc:${d.id}`),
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
        pending={pending}
        level={level}
        readOnly={readOnly}
      />

      <TrySearch key={tryKey} search={(q) => searchAgent(id, q)} level={level} />
    </div>
  );
}
