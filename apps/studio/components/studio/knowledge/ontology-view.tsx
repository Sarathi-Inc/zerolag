"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ArrowLeft, CloudOff, Network } from "lucide-react";
import { errorMessage } from "@/lib/api";
import {
  activateOntology,
  draftOntology,
  getOntology,
  listBases,
  listSuggestions,
  uploadOntology,
  type KnowledgeBase,
  type OntologyState,
  type OntologyVersion,
  type OntologySummary,
  type RelationType,
  type ReviewResult,
  type Suggestion,
} from "@/lib/knowledge";
import { PageHeader } from "@/components/studio/page-header";
import { EmptyState } from "@/components/studio/empty-state";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { notRequeuedLines, requeuedLine, Suggestions } from "./suggestions";

export const BASE_TYPES = ["Document", "Section", "Person", "Organisation", "Place", "Date", "Amount", "Product", "Event"];
export const ONTOLOGY_EXTENSIONS = ["yaml", "yml", "owl", "rdf", "ttl", "xml"];
export const ONTOLOGY_MAX_BYTES = 5 * 1024 * 1024;
export const ONTOLOGY_TOO_BIG = "This ontology file is larger than 5 MB.";
export const ONTOLOGY_BAD_TYPE = "Upload a YAML file (.yaml or .yml) or an OWL file (.owl, .rdf, .ttl or .xml).";
export const DRAFT_NOTE = "Drafting uses a model and costs a few cents.";

/** Friendly names for versions: "Version N · date", numbered oldest first; the base is "Built-in base". */
export function versionNames(versions: OntologyVersion[]): Record<string, string> {
  const saved = versions
    .map((v, i) => ({ v, i }))
    .filter(({ v }) => !v.base)
    .sort((a, b) => (a.v.created_at ?? "").localeCompare(b.v.created_at ?? "") || b.i - a.i);
  const names: Record<string, string> = {};
  saved.forEach(({ v }, n) => {
    const date = v.created_at ? new Date(v.created_at).toLocaleDateString() : "";
    names[v.version] = `Version ${n + 1}${date ? ` · ${date}` : ""}`;
  });
  for (const v of versions) if (v.base) names[v.version] = "Built-in base";
  return names;
}

/** A guard that lets one run at a time, synchronously (state would lag a fast second click). */
export function singleFlight() {
  let busy = false;
  return async <T,>(fn: () => Promise<T>): Promise<T | undefined> => {
    if (busy) return undefined;
    busy = true;
    try {
      return await fn();
    } finally {
      busy = false;
    }
  };
}

export const isBaseType = (name: string) => BASE_TYPES.includes(name);
export const relationLabel = (r: Pick<RelationType, "source" | "name" | "target">) => `${r.source} —${r.name}→ ${r.target}`;

/** A sentence for a file the server would refuse, or null when it is worth sending. */
export function ontologyFileProblem(file: Pick<File, "name" | "size">): string | null {
  const ext = file.name.includes(".") ? file.name.split(".").pop()!.toLowerCase() : "";
  if (!ONTOLOGY_EXTENSIONS.includes(ext)) return ONTOLOGY_BAD_TYPE;
  if (file.size > ONTOLOGY_MAX_BYTES) return ONTOLOGY_TOO_BIG;
  return null;
}

function OntologyDetails({ ontology }: { ontology: OntologySummary }) {
  return (
    <div className="grid gap-6">
      <section aria-label="Entity types">
        <h3 className="mb-2 text-[15px] font-medium text-text">Types</h3>
        <ul className="grid gap-2 sm:grid-cols-2">
          {ontology.entity_types.map((t) => (
            <li key={t.name} className="rounded-card border border-border bg-surface p-3">
              <p className="flex items-center gap-2 text-[15px] font-medium text-text">
                {t.name}
                {isBaseType(t.name) ? <Badge variant="secondary">Shared</Badge> : null}
              </p>
              {t.description ? <p className="mt-1 text-[13px] text-muted">{t.description}</p> : null}
              {t.aliases.length > 0 ? <p className="mt-1 text-[13px] text-muted">Also called: {t.aliases.join(", ")}</p> : null}
              {t.examples.length > 0 ? <p className="mt-1 text-[13px] text-muted">For example: {t.examples.join(", ")}</p> : null}
            </li>
          ))}
        </ul>
      </section>
      <section aria-label="Relationships">
        <h3 className="mb-2 text-[15px] font-medium text-text">Relationships</h3>
        {ontology.relation_types.length === 0 ? (
          <p className="text-[14px] text-muted">No relationships yet.</p>
        ) : (
          <ul className="grid gap-2">
            {ontology.relation_types.map((r) => (
              <li key={r.name} className="rounded-card border border-border bg-surface p-3">
                <p className="text-[14px] font-medium text-text">{relationLabel(r)}</p>
                {r.description ? <p className="mt-1 text-[13px] text-muted">{r.description}</p> : null}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function Section({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) {
  return (
    <section className="mt-8">
      <h2 className="text-xl font-semibold text-text">{title}</h2>
      {note ? <p className="mt-1 text-[14px] text-muted">{note}</p> : null}
      <div className="mt-3">{children}</div>
    </section>
  );
}

export function OntologyView() {
  const [state, setState] = useState<OntologyState | null>(null);
  const [suggestions, setSuggestions] = useState<Suggestion[]>([]);
  const [bases, setBases] = useState<KnowledgeBase[]>([]);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [notice, setNotice] = useState<string[]>([]);
  const [activating, setActivating] = useState<string | null>(null);
  const [activateError, setActivateError] = useState<string | null>(null);

  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [report, setReport] = useState<{ version: string; skipped: string[] } | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const activateGuard = useRef(singleFlight()).current;
  const draftGuard = useRef(singleFlight()).current;
  const uploadGuard = useRef(singleFlight()).current;
  const [activated, setActivated] = useState<string[]>([]);

  const [kbId, setKbId] = useState("");
  const [drafting, setDrafting] = useState(false);
  const [draftError, setDraftError] = useState<string | null>(null);
  const [draft, setDraft] = useState<{ version: string; ontology: OntologySummary } | null>(null);

  async function refresh() {
    const [s, sug] = await Promise.all([getOntology(), listSuggestions()]);
    setState(s);
    setSuggestions(sug);
  }

  useEffect(() => {
    let live = true;
    Promise.all([getOntology(), listSuggestions(), listBases()]).then(
      ([s, sug, b]) => {
        if (!live) return;
        setState(s);
        setSuggestions(sug);
        setBases(b);
      },
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [attempt]);

  const makeActive = (version: string) =>
    activateGuard(async () => {
      setActivating(version);
      setActivateError(null);
      try {
        await activateOntology(version);
        setActivated((a) => [...a, version]);
        if (draft?.version === version) setDraft(null);
      } catch (err) {
        setActivateError(errorMessage(err));
        setActivating(null);
        return;
      }
      try {
        await refresh();
      } catch {
        /* activated; the next load corrects the list */
      }
      setActivating(null);
    });

  const onFile = (file: File | undefined) =>
    uploadGuard(async () => {
      if (!file) return;
      setReport(null);
      const problem = ontologyFileProblem(file);
      if (problem) return setUploadError(problem);
      setUploading(true);
      setUploadError(null);
      try {
        const r = await uploadOntology(file);
        setReport({ version: r.version, skipped: r.skipped });
      } catch (err) {
        setUploadError(errorMessage(err));
        setUploading(false);
        if (fileRef.current) fileRef.current.value = "";
        return;
      }
      try {
        await refresh();
      } catch {
        /* saved; the next load corrects the list */
      }
      setUploading(false);
      if (fileRef.current) fileRef.current.value = "";
    });

  const runDraft = () =>
    draftGuard(async () => {
      if (!kbId) return;
      setDrafting(true);
      setDraftError(null);
      setDraft(null);
      try {
        const r = await draftOntology(kbId);
        setDraft({ version: r.version, ontology: r.ontology });
      } catch (err) {
        setDraftError(errorMessage(err));
        setDrafting(false);
        return;
      }
      try {
        await refresh();
      } catch {
        /* drafted; the next load corrects the list */
      }
      setDrafting(false);
    });

  async function reviewed(result: ReviewResult) {
    setSuggestions((prev) => prev.map((s) => (s.id === result.suggestion.id ? result.suggestion : s)));
    setNotice(result.suggestion.status === "accepted" ? [result.message, requeuedLine(result), ...notRequeuedLines(result)].filter((x): x is string => !!x) : []);
    if (result.suggestion.status === "accepted") {
      try {
        await refresh();
      } catch {
        /* the list stays as it was; the next load corrects it */
      }
    }
  }

  const names = state ? versionNames(state.versions) : {};

  const header = (
    <>
      <Link href="/knowledge" className="mb-3 inline-flex items-center gap-1 text-[13px] text-muted hover:text-text">
        <ArrowLeft className="size-3.5" aria-hidden="true" /> Knowledge
      </Link>
      <PageHeader title="Ontology" description="The kinds of things and links Zerolag looks for in your documents." />
    </>
  );

  if (failed)
    return (
      <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
        {header}
        <div className="mt-6">
          <EmptyState
            icon={CloudOff}
            title="Can't load your ontology"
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
        </div>
      </div>
    );

  return (
    <div className="mx-auto w-full max-w-[1100px] pb-12 pt-6 md:pt-8">
      {header}
      {!state ? (
        <Skeleton className="mt-6 h-40 rounded-card" />
      ) : (
        <>
          <Section title="Active ontology" note={`Version ${state.active_version}`}>
            <OntologyDetails ontology={state.ontology} />
          </Section>

          <Section title="Versions">
            <ul aria-label="Ontology versions" className="flex flex-col gap-2">
              {state.versions.map((v) => (
                <li key={v.version} className="flex items-center gap-3 rounded-card border border-border bg-surface px-4 py-2.5">
                  <span className="min-w-0 flex-1 truncate text-[14px] text-text">
                    {names[v.version] ?? "Version"}
                  </span>
                  {v.active ? (
                    <Badge>Active</Badge>
                  ) : (
                    <Button size="sm" variant="secondary" disabled={activating !== null} onClick={() => makeActive(v.version)}>
                      Make active
                    </Button>
                  )}
                </li>
              ))}
            </ul>
            {activateError ? (
              <p role="alert" className="mt-2 text-[13px] text-danger">
                {activateError}
              </p>
            ) : null}
          </Section>

          <Section title="Upload an ontology" note="A YAML or OWL file, up to 5 MB. It is saved as a new version; you choose when to make it active.">
            <input
              ref={fileRef}
              type="file"
              accept=".yaml,.yml,.owl,.rdf,.ttl,.xml"
              aria-label="Ontology file"
              className="sr-only"
              onChange={(e) => onFile(e.target.files?.[0])}
            />
            <Button variant="secondary" disabled={uploading} onClick={() => fileRef.current?.click()}>
              {uploading ? "Uploading…" : "Upload an ontology"}
            </Button>
            {uploadError ? (
              <p role="alert" className="mt-2 text-[13px] text-danger">
                {uploadError}
              </p>
            ) : null}
            {report ? (
              <div className="mt-3 rounded-card border border-border bg-surface p-3 text-[13px]" role="status">
                <p className="text-text">Saved as a new version.</p>
                {report.skipped.length > 0 ? (
                  <>
                    <p className="mt-2 text-muted">Some parts of the file were skipped:</p>
                    <ul className="mt-1 list-disc pl-5 text-muted">
                      {report.skipped.map((line, i) => (
                        <li key={i}>{line}</li>
                      ))}
                    </ul>
                  </>
                ) : (
                  <p className="mt-1 text-muted">Nothing was skipped.</p>
                )}
                {activated.includes(report.version) ? null : (
                  <Button className="mt-3" size="sm" disabled={activating !== null} onClick={() => makeActive(report.version)}>
                    Make active
                  </Button>
                )}
              </div>
            ) : null}
          </Section>

          <Section title="Draft from documents" note={DRAFT_NOTE}>
            {bases.length === 0 ? (
              <p className="text-[14px] text-muted">Add a knowledge base with documents first.</p>
            ) : (
              <div className="flex flex-wrap items-center gap-2">
                <select
                  aria-label="Knowledge base to draft from"
                  className="h-10 rounded-input border border-input bg-surface px-2.5 text-sm text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                  value={kbId}
                  onChange={(e) => setKbId(e.target.value)}
                >
                  <option value="">Choose a knowledge base</option>
                  {bases.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name}
                    </option>
                  ))}
                </select>
                <Button variant="secondary" disabled={!kbId || drafting} onClick={runDraft}>
                  <Network aria-hidden="true" /> {drafting ? "Drafting…" : "Draft from documents"}
                </Button>
              </div>
            )}
            {draftError ? (
              <p role="alert" className="mt-2 text-[13px] text-danger">
                {draftError}
              </p>
            ) : null}
            {draft ? (
              <div className="mt-4 rounded-card border border-border p-4" role="status">
                <div className="mb-3 flex items-center gap-3">
                  <p className="flex-1 text-[15px] font-medium text-text">Proposed version</p>
                  <Button size="sm" disabled={activating !== null} onClick={() => makeActive(draft.version)}>
                    Make active
                  </Button>
                </div>
                <OntologyDetails ontology={draft.ontology} />
              </div>
            ) : null}
          </Section>

          <Section title="Suggestions">
            {notice.length > 0 ? (
              <div role="status" className="mb-3 rounded-card border border-border bg-surface-muted p-3 text-[13px] text-text">
                {notice.map((line, i) => (
                  <p key={i}>{line}</p>
                ))}
              </div>
            ) : null}
            <Suggestions suggestions={suggestions} typeNames={state.ontology.entity_types.map((t) => t.name)} onReviewed={reviewed} />
          </Section>
        </>
      )}
    </div>
  );
}
