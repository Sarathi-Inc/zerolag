"use client";

import { useState } from "react";
import { Trash2 } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { deleteDocument, type KnowledgeDocument } from "@/lib/knowledge";
import { formatUsd } from "@/lib/money";
import { relativeTime } from "@/components/studio/agent-row";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import { chipFor, deleteConfirm, LOW_QUALITY } from "./doc-status";

export function DocumentTable({
  documents,
  onChanged,
}: {
  documents: KnowledgeDocument[];
  onChanged: () => void;
}) {
  const [deleting, setDeleting] = useState<KnowledgeDocument | null>(null);
  const showCost = documents.some((d) => d.cost_usd > 0);

  return (
    <>
      <div className="overflow-x-auto rounded-card border border-border bg-surface">
        <table className="w-full min-w-[560px] text-left text-[14px]">
          <caption className="sr-only">Documents in this knowledge base</caption>
          <thead>
            <tr className="border-b border-border text-[13px] text-muted">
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
                    {d.job ? null : (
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
          } catch (err) {
            toast(errorMessage(err));
          }
          onChanged();
        }}
      />
    </>
  );
}
