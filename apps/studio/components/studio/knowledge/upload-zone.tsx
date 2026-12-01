"use client";

import { useRef, useState } from "react";
import { UploadCloud } from "lucide-react";
import { errorMessage } from "@/lib/api";
import { ALLOWED_EXTENSIONS, validateFiles, type FileProblem, type QueuedUpload } from "@/lib/knowledge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/** Drop or choose files; each invalid one gets its own sentence, the valid ones upload. */
export function UploadZone({
  upload,
  existing,
  existingNames,
  onUploaded,
  label = "Add documents",
}: {
  upload: (files: File[], onProgress: (fraction: number) => void) => Promise<QueuedUpload[]>;
  existing: number;
  existingNames: string[];
  onUploaded: () => void;
  label?: string;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [problems, setProblems] = useState<FileProblem[]>([]);
  const [failure, setFailure] = useState<string | null>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const busy = progress !== null;

  async function handle(list: FileList | File[] | null) {
    const files = list ? Array.from(list) : [];
    if (files.length === 0 || busy) return;
    const { valid, invalid } = validateFiles(files, existing, existingNames);
    setProblems(invalid);
    setFailure(null);
    if (valid.length === 0) return;
    setProgress(0);
    try {
      await upload(valid, setProgress);
    } catch (err) {
      setFailure(errorMessage(err));
    } finally {
      setProgress(null);
      if (input.current) input.current.value = "";
    }
    onUploaded();
  }

  return (
    <div>
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setOver(false);
          void handle(e.dataTransfer.files);
        }}
        className={cn(
          "flex flex-col items-center gap-3 rounded-card border border-dashed border-border bg-surface px-6 py-8 text-center transition-colors",
          over && "border-primary bg-primary-soft",
        )}
      >
        <span className="flex size-10 items-center justify-center rounded-card bg-primary-soft text-primary">
          <UploadCloud className="size-5" aria-hidden="true" />
        </span>
        <p className="text-[15px] text-text">Drag files here, or choose them from your computer.</p>
        <p className="text-[13px] text-muted">
          PDF, Word, Excel, CSV, Markdown, HTML, text and images. Up to 20 files at a time, 50 MB each.
        </p>
        <input
          ref={input}
          id="kb-files"
          type="file"
          multiple
          className="sr-only"
          tabIndex={-1}
          aria-label={label}
          accept={ALLOWED_EXTENSIONS.map((e) => `.${e}`).join(",")}
          onChange={(e) => void handle(e.target.files)}
        />
        <Button type="button" disabled={busy} onClick={() => input.current?.click()}>
          {busy ? "Uploading…" : label}
        </Button>
        {busy ? (
          <div
            role="progressbar"
            aria-label="Upload progress"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round((progress ?? 0) * 100)}
            className="h-1.5 w-full max-w-xs overflow-hidden rounded-full bg-surface-muted"
          >
            <div className="h-full bg-primary transition-[width]" style={{ width: `${Math.round((progress ?? 0) * 100)}%` }} />
          </div>
        ) : null}
      </div>
      {failure ? (
        <p role="alert" className="mt-2 text-[13px] text-danger">
          {failure}
        </p>
      ) : null}
      {problems.length > 0 ? (
        <ul aria-label="Files that were not uploaded" className="mt-2 flex flex-col gap-1">
          {problems.map((p, i) => (
            <li key={`${p.file.name}-${i}`} role="alert" className="text-[13px] text-danger">
              <span className="font-medium">{p.file.name}</span>: {p.message}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
