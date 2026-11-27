"use client";

import { useState, type DragEvent } from "react";
import Link from "next/link";
import { ArrowUpRight, UploadCloud } from "lucide-react";
import type { AddSourceInput } from "@/lib/data";
import { FieldError } from "@/components/studio/field-error";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";

const CONNECTED = ["Google Drive", "Notion", "Postgres"];

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** Accepts http(s) URLs with a dotted host. Returns the display name, or null. */
export function parseWebsite(raw: string): string | null {
  try {
    const u = new URL(raw.trim());
    if (u.protocol !== "https:" && u.protocol !== "http:") return null;
    if (!u.hostname.includes(".")) return null;
    return `${u.host}${u.pathname === "/" ? "" : u.pathname}${u.search}`;
  } catch {
    return null;
  }
}

export function AddSourceDialog({
  open,
  onOpenChange,
  onAdd,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onAdd: (input: AddSourceInput) => Promise<void> | void;
}) {
  const [url, setUrl] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [fileError, setFileError] = useState<string | null>(null);

  async function finish(input: AddSourceInput) {
    setBusy(true);
    await onAdd(input);
    setBusy(false);
    setUrl("");
    setError(null);
    onOpenChange(false);
  }

  function pickFile(file: File | undefined) {
    if (!file) return;
    if (!/\.(pdf|docx|txt|md)$/i.test(file.name)) return setFileError("That file type isn't supported");
    setFileError(null);
    finish({ kind: "file", name: file.name, detail: formatSize(file.size) });
  }

  function submitUrl() {
    const name = parseWebsite(url);
    if (!name) return setError("Enter a valid URL");
    finish({ kind: "website", name });
  }

  function onDrop(e: DragEvent) {
    e.preventDefault();
    setDragging(false);
    pickFile(e.dataTransfer.files[0]);
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="text-xl font-semibold">Add source</DialogTitle>
          <DialogDescription>Choose what the agent can use to answer questions.</DialogDescription>
        </DialogHeader>
        <Tabs defaultValue="file" className="gap-4">
          <TabsList className="h-10 w-full">
            <TabsTrigger value="file">Upload file</TabsTrigger>
            <TabsTrigger value="website">Website</TabsTrigger>
            <TabsTrigger value="connected">Connected source</TabsTrigger>
          </TabsList>
          <TabsContent value="file">
            <label
              onDragOver={(e) => {
                e.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={onDrop}
              className={cn(
                "flex cursor-pointer flex-col items-center gap-2 rounded-card border border-dashed border-border px-6 py-10 text-center transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-primary",
                dragging ? "bg-primary-soft" : "bg-surface-muted/50 hover:bg-surface-muted",
              )}
            >
              <UploadCloud className="size-6 text-primary" aria-hidden="true" />
              <span className="text-[15px] font-medium text-text">Drag a file here, or browse</span>
              <span className="text-[13px] text-muted">PDF, DOCX, TXT or Markdown</span>
              <input
                type="file"
                aria-label="Choose a file"
                className="sr-only"
                accept=".pdf,.docx,.txt,.md"
                disabled={busy}
                onChange={(e) => pickFile(e.target.files?.[0])}
              />
            </label>
            {fileError ? <div className="mt-3"><FieldError>{fileError}</FieldError></div> : null}
          </TabsContent>
          <TabsContent value="website">
            <form
              className="flex flex-col gap-3"
              onSubmit={(e) => {
                e.preventDefault();
                submitUrl();
              }}
              noValidate
            >
              <label htmlFor="source-url" className="text-[13px] font-medium text-text">
                Website URL
              </label>
              <Input
                id="source-url"
                inputMode="url"
                placeholder="https://docs.example.com"
                value={url}
                aria-invalid={error ? true : undefined}
                aria-describedby={error ? "source-url-error" : undefined}
                onChange={(e) => {
                  setUrl(e.target.value);
                  setError(null);
                }}
              />
              {error ? <FieldError id="source-url-error">{error}</FieldError> : null}
              <p className="text-[13px] text-muted">The agent reads the pages on this site and keeps them up to date.</p>
              <Button type="submit" disabled={busy} className="self-end">
                Add website
              </Button>
            </form>
          </TabsContent>
          <TabsContent value="connected">
            <ul className="divide-y divide-border rounded-card border border-border">
              {CONNECTED.map((name) => (
                <li key={name}>
                  <Link
                    href="/integrations"
                    className="flex items-center justify-between gap-2 px-4 py-3 text-[15px] text-text hover:bg-surface-muted"
                  >
                    {name}
                    <ArrowUpRight className="size-4 text-muted" aria-hidden="true" />
                  </Link>
                </li>
              ))}
            </ul>
            <p className="mt-3 text-[13px] text-muted">Connect an account on Integrations first, then pick its data here.</p>
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}
