"use client";

import { useState } from "react";
import { Trash2 } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { deleteDocument, dismissUpload, type KnowledgeDocument } from "@/lib/knowledge";
import { formatUsd } from "@/lib/money";
import { relativeTime } from "@/components/studio/agent-row";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { chipFor, deleteConfirm, LOW_QUALITY } from "./doc-status";

export function DocumentTable({
  documents,
  onChanged,
  toggle,
  kbId,
  caption = "Documents in this collection",
  readOnly = false,
}: {
  /** no delete or dismiss (a collaborator looking at the agent's documents) */
  readOnly?: boolean;
  documents: KnowledgeDocument[];
  onChanged: () => void;
  /** Lets failed uploads (rows with no document) be dismissed. */
  kbId?: string;
  /** Screen-reader caption for the table. */
  caption?: string;
  /** Optional per-document switch column (agent checklist). */
  toggle?: { isOn: (d: KnowledgeDocument) => boolean; isPending?: (d: KnowledgeDocument) => boolean; onChange: (d: KnowledgeDocument, on: boolean) => void };
}) {
  const [deleting, setDeleting] = useState<KnowledgeDocument | null>(null);
  const [dismissing, setDismissing] = useState<Set<string>>(new Set());
  const showCost = documents.some((d) => d.cost_usd > 0);

  return (
    <>
      <div className="overflow-x-auto rounded-card border border-border bg-surface">
        <table className="w-full min-w-[560px] text-left text-[14px]">
          <caption className="sr-only">{caption}</caption>
          <thead>
            <tr className="border-b border-border text-[13px] text-muted">
              {toggle ? (
                <th scope="col" className="w-16 px-4 py-2.5 font-medium">Use</th>
              ) : null}
              <th scope="col" className="px-4 py-2.5 font-medium">Name</th>
              <th scope="col" className="px-3 py-2.5 font-medium">Status</th>
              <th scope="col" className="px-3 py-2.5 text-right font-medium">Pages</th>
              <th scope="col" className="px-3 py-2.5 font-medium">Added</th>
              {showCost ? (
                <th scope="col" className="px-3 py-2.5 text-right font-medium">Cost</th>
              ) : null}
              <th scope="col" className="w-12 px-3 py-2.5">
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {documents.map((d) => {
              const chip = chipFor(d);
              return (
                <tr key={d.id} className="border-b border-border last:border-b-0 align-top">
                  {toggle ? (
                    <td className="px-4 py-3">
                      {d.job ? null : (
                        <Switch
                          size="sm"
                          checked={toggle.isOn(d)}
                          disabled={d.status !== "ready" || toggle.isPending?.(d)}
                          aria-label={`Use ${d.title}`}
                          onCheckedChange={(on) => toggle.onChange(d, on)}
                        />
                      )}
                    </td>
                  ) : null}
                  <td className="max-w-[320px] px-4 py-3">
                    <span className="block truncate font-medium text-text">{d.title}</span>
                    {d.status === "failed" && d.filename && d.filename !== d.title ? (
                      <span className="block truncate text-[13px] text-muted">{d.filename}</span>
                    ) : null}
                    {d.status === "failed" && d.error ? (
                      <span className="mt-0.5 block text-[13px] text-danger">{d.error}</span>
                    ) : null}
                    {d.quality === "low" ? (
                      <span className="mt-0.5 block text-[13px] text-muted">{LOW_QUALITY}</span>
                    ) : null}
                  </td>
                  <td className="px-3 py-3">
                    <StatusChip status={chip.status} label={chip.label} />
                  </td>
                  <td className="px-3 py-3 text-right tabular-nums text-muted">{d.pages ?? "–"}</td>
                  <td className="whitespace-nowrap px-3 py-3 text-muted">{relativeTime(d.created_at)}</td>
                  {showCost ? (
                    <td className="px-3 py-3 text-right tabular-nums text-muted">
                      {d.cost_usd > 0 ? formatUsd(d.cost_usd) : ""}
                    </td>
                  ) : null}
                  <td className="px-3 py-2">
                    {readOnly ? null : d.job ? (
                      d.status === "failed" && kbId ? (
                        <Button
                          variant="tertiary"
                          size="sm"
                          className="text-muted"
                          aria-label={`Dismiss failed upload ${d.title}`}
                          disabled={dismissing.has(d.id)}
                          onClick={async () => {
                            setDismissing((s) => new Set(s).add(d.id));
                            try {
                              await dismissUpload(kbId, d.id);
                              onChanged();
                            } catch (err) {
                              toast(errorMessage(err));
                            } finally {
                              setDismissing((s) => {
                                const n = new Set(s);
                                n.delete(d.id);
                                return n;
                              });
                            }
                          }}
                        >
                          Dismiss
                        </Button>
                      ) : null
                    ) : (
                      <Button
                        variant="tertiary"
                        size="icon"
                        className="size-8 text-muted"
                        aria-label={`Delete ${d.title}`}
                        onClick={() => setDeleting(d)}
                      >
                        <Trash2 />
                      </Button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={deleting ? `Delete ${deleting.title}?` : "Delete document?"}
        description={deleting ? deleteConfirm(deleting) : ""}
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          if (!deleting) return;
          try {
            await deleteDocument(deleting.id);
            onChanged();
          } catch (err) {
            toast(errorMessage(err));
          }
        }}
      />
    </>
  );
}
