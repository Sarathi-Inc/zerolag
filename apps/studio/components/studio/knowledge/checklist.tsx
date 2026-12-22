"use client";

import { useState } from "react";
import Link from "next/link";
import { ChevronDown, ChevronRight, Plus } from "lucide-react";
import type { AgentKnowledge, ChecklistDocument } from "@/lib/knowledge";
import { relativeTime } from "@/components/studio/agent-row";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { levelLabel } from "./collections";
import { chipFor } from "./doc-status";

/** The small level label on a checklist entry (Personal, Company or the department's name). */
function LevelLabel({ level }: { level: string | null }) {
  if (!level) return null;
  return <span className="shrink-0 rounded-full border border-border px-2 py-0.5 font-mono text-[11px] text-ink-3">{level}</span>;
}

type Connected = AgentKnowledge["connected"][number];

function ConnectedBase({
  kb,
  onBase,
  onDocument,
  pending,
  readOnly,
}: {
  kb: Connected;
  readOnly: boolean;
  pending: (key: string) => boolean;
  onBase: (on: boolean) => void;
  onDocument: (d: ChecklistDocument, on: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const ready = kb.documents.filter((d) => d.status === "ready").length;
  const listId = `kb-docs-${kb.id}`;
  const hidden = kb.can_read === false;
  return (
    <li className="rounded-card border border-border bg-surface">
      <div className="flex items-center gap-3 px-4 py-3">
        <Button
          variant="tertiary"
          size="icon"
          className="size-8 shrink-0 text-muted"
          aria-expanded={open}
          aria-controls={listId}
          aria-label={`${open ? "Hide" : "Show"} documents in ${kb.name}`}
          onClick={() => setOpen(!open)}
        >
          {open ? <ChevronDown /> : <ChevronRight />}
        </Button>
        <div className="min-w-0 flex-1">
          <p className="flex min-w-0 items-center gap-2">
            <span className="truncate text-[15px] font-medium text-text">{kb.name}</span>
            <LevelLabel level={levelLabel(kb)} />
          </p>
          <p className="text-[13px] text-muted">
            {hidden ? "Its documents are hidden from you." : `${ready} ${ready === 1 ? "document" : "documents"} ready`}
          </p>
        </div>
        <Switch
          checked={kb.enabled}
          disabled={readOnly || pending(`kb:${kb.id}`)}
          aria-label={`Use ${kb.name}`}
          onCheckedChange={onBase}
        />
      </div>
      {open ? (
        <ul id={listId} className="border-t border-border">
          {hidden ? (
            <li className="px-4 py-3 text-[14px] text-muted">Its documents are hidden from you.</li>
          ) : kb.documents.length === 0 ? (
            <li className="px-4 py-3 text-[14px] text-muted">This collection has no documents yet.</li>
          ) : (
            kb.documents.map((d) => {
              const chip = chipFor(d);
              return (
                <li key={d.id} className="flex items-center gap-3 border-b border-border px-4 py-2.5 last:border-b-0">
                  <Switch
                    size="sm"
                    checked={d.enabled}
                    disabled={readOnly || !kb.enabled || d.status !== "ready" || pending(`doc:${d.id}`)}
                    aria-label={`Use ${d.title}`}
                    onCheckedChange={(on) => onDocument(d, on)}
                  />
                  <span className="min-w-0 flex-1 truncate text-[14px] text-text">{d.title}</span>
                  <StatusChip status={chip.status} label={chip.label} />
                  <span className="hidden text-[13px] text-muted sm:inline">{relativeTime(d.created_at)}</span>
                </li>
              );
            })
          )}
        </ul>
      ) : null}
    </li>
  );
}

export function Checklist({
  connected,
  available,
  onBase,
  onDocument,
  onConnect,
  pending,
  level = 2,
  readOnly = false,
}: {
  pending: (key: string) => boolean;
  /** a collaborator: they see what the agent reads, only the owner changes it */
  readOnly?: boolean;
  /** Its heading's level: 3 when it sits under a page section's h2 (an agent's Setup). */
  level?: 2 | 3;
  connected: Connected[];
  available: AgentKnowledge["available"];
  onBase: (kbId: string, on: boolean) => void;
  onDocument: (d: ChecklistDocument, on: boolean) => void;
  onConnect: (kbId: string) => void;
}) {
  const [adding, setAdding] = useState(false);
  const connectedIds = new Set(connected.map((c) => c.id));
  const choices = available.filter((a) => !connectedIds.has(a.id));
  const Heading = level === 3 ? "h3" : "h2";
  return (
    <section aria-labelledby="company-knowledge-title">
      <div className="flex items-center justify-between gap-3">
        <Heading id="company-knowledge-title" className="text-xl font-semibold text-text">
          Company collections
        </Heading>
        {readOnly ? null : (
          <Button variant="secondary" aria-expanded={adding} onClick={() => setAdding(!adding)}>
            <Plus aria-hidden="true" /> Add a collection
          </Button>
        )}
      </div>
      {adding && !readOnly ? (
        <div className="mt-3 rounded-card border border-border bg-surface p-4">
          {choices.length === 0 ? (
            <p className="text-[15px] text-muted">
              There is no collection to add yet.{" "}
              <Link href="/knowledge" className="font-medium text-primary underline-offset-2 hover:underline">
                Create a collection
              </Link>
              .
            </p>
          ) : (
            <ul aria-label="Collections you can add" className="flex flex-col gap-2">
              {choices.map((a) => (
                <li key={a.id} className="flex items-center gap-3">
                  <span className="min-w-0 flex-1 truncate text-[15px] text-text">{a.name}</span>
                  <LevelLabel level={levelLabel(a)} />
                  <span className="text-[13px] text-muted">
                    {a.document_count} {a.document_count === 1 ? "document" : "documents"}
                  </span>
                  <Button
                    variant="secondary"
                    aria-label={`Add ${a.name}`}
                    onClick={() => {
                      onConnect(a.id);
                      setAdding(false);
                    }}
                  >
                    Add
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : null}
      {connected.length === 0 ? (
        <p className="mt-3 text-[15px] text-muted">No collection is connected to this agent.</p>
      ) : (
        <ul className="mt-3 flex flex-col gap-3">
          {connected.map((kb) => (
            <ConnectedBase
              key={kb.id}
              kb={kb}
              onBase={(on) => onBase(kb.id, on)}
              onDocument={onDocument}
              pending={pending}
              readOnly={readOnly}
            />
          ))}
        </ul>
      )}
    </section>
  );
}
