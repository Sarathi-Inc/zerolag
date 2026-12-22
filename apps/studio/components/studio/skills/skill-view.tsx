"use client";

import { Suspense, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { ChevronLeft, CloudOff, Plus, Share2, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { ApiError, errorMessage } from "@/lib/api";
import {
  SOURCE_LABELS,
  acceptVersion,
  agentsBehind,
  authorLabel,
  checkUpdate,
  copySkill,
  deleteSkill,
  getSkill,
  getSkillVersion,
  isEditable,
  isOwnSkill,
  levelLabel,
  pendingFrom,
  sharedByLine,
  saveSkill,
  setDelegate,
  updateAllAgents,
  updateAllSummary,
  usedByLine,
  type SkillDetail,
  type SkillText,
  type UpdateCheck,
} from "@/lib/skills";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { EmptyState } from "@/components/studio/empty-state";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SkillShareDialog } from "./skill-share-dialog";

const FILE_NOTE = "Reference files are text only: .md, .txt, .csv, .json, .yaml or .yml.";

/** What deleting says: a skill an agent still uses can't go. */
export function deleteNote(usedBy: number): string {
  return usedBy > 0
    ? `${usedByLine(usedBy)}. Take it off ${usedBy === 1 ? "that agent" : "those agents"} first; Zerolag won't delete a skill that's in use.`
    : "This removes the skill and all its versions. Delegate stops using it.";
}

/** Under the text when the person can't change it: Zerolag's, or a colleague's shared to use. */
export function readOnlyNote(level: SkillDetail["level"]): string {
  return level === "zerolag"
    ? "Zerolag's own skills can't be changed. Copy one to make it yours."
    : "This skill is shared with you to use. Only its owner or an editor can change it. Copy it to make your own.";
}

/** Under the text of a colleague's skill shared with the person to edit. */
export const editNote = (owner: string) =>
  `Your changes are saved as a new version of ${owner}'s skill. Their Delegate keeps its version until they accept yours.`;

function Block({ id, title, children, aside }: { id: string; title: string; children: React.ReactNode; aside?: React.ReactNode }) {
  return (
    <section aria-labelledby={id} className="flex min-w-0 flex-col gap-3">
      <div className="flex items-center justify-between gap-3">
        <h2 id={id} className="text-xl font-semibold text-text">
          {title}
        </h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

/** The skill's text: editable for its owner and an edit share, read-only for Zerolag's and a use share. */
function Editor({ skill, onSaved }: { skill: SkillDetail; onSaved: () => void | Promise<void> }) {
  const editable = isEditable(skill);
  const [description, setDescription] = useState(skill.description);
  const [body, setBody] = useState(skill.body);
  const [files, setFiles] = useState<[string, string][]>(Object.entries(skill.files));
  const [newPath, setNewPath] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dirty =
    description !== skill.description || body !== skill.body || JSON.stringify(files) !== JSON.stringify(Object.entries(skill.files));

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await saveSkill(skill.name, { description, body, files: Object.fromEntries(files), license: skill.license }, false, skill.owner_id);
      toast("Saved as a new version.");
      await onSaved();
    } catch (e) {
      setError(errorMessage(e, "Couldn't save the skill — try again."));
    } finally {
      setBusy(false);
    }
  }

  const addFile = () => {
    const path = newPath.trim();
    if (!path || files.some(([p]) => p === path)) return;
    setFiles([...files, [path, ""]]);
    setNewPath("");
  };

  return (
    <div className="flex flex-col gap-4">
      <div>
        <label htmlFor="sk-desc" className="mb-1.5 block text-[13px] font-medium text-text">
          What it&apos;s for and when to use it
        </label>
        <Input id="sk-desc" value={description} maxLength={300} readOnly={!editable} onChange={(e) => setDescription(e.target.value)} />
      </div>
      <div>
        <label htmlFor="sk-body" className="mb-1.5 block text-[13px] font-medium text-text">
          Steps
        </label>
        <Textarea id="sk-body" value={body} rows={12} readOnly={!editable} className="font-mono text-[13.5px]" onChange={(e) => setBody(e.target.value)} />
      </div>
      {files.length || editable ? (
        <div className="flex flex-col gap-3">
          <h3 className="text-[15px] font-semibold text-text">Reference files</h3>
          {files.map(([path, text], i) => (
            <div key={path}>
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <label htmlFor={`sk-file-${i}`} className="font-mono text-[13px] text-text">
                  {path}
                </label>
                {editable ? (
                  <Button size="sm" variant="tertiary" aria-label={`Remove ${path}`} onClick={() => setFiles(files.filter(([p]) => p !== path))}>
                    Remove
                  </Button>
                ) : null}
              </div>
              <Textarea
                id={`sk-file-${i}`}
                value={text}
                rows={5}
                readOnly={!editable}
                className="font-mono text-[13px]"
                onChange={(e) => setFiles(files.map(([p, t]) => (p === path ? [p, e.target.value] : [p, t])))}
              />
            </div>
          ))}
          {editable ? (
            <div className="flex flex-wrap items-center gap-2">
              <Input
                aria-label="New file name"
                placeholder="examples.md"
                value={newPath}
                className="max-w-60"
                onChange={(e) => setNewPath(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    addFile();
                  }
                }}
              />
              <Button size="sm" variant="secondary" disabled={!newPath.trim()} onClick={addFile}>
                <Plus aria-hidden="true" /> Add file
              </Button>
              <span className="text-[12px] text-muted">{FILE_NOTE}</span>
            </div>
          ) : null}
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="text-[14px] text-danger">
          {error}
        </p>
      ) : null}
      {editable ? (
        <div className="flex flex-col gap-2">
          {skill.level === "edit" && skill.shared_by ? <p className="text-[13px] text-muted">{editNote(skill.shared_by)}</p> : null}
          <div>
            <Button disabled={!dirty || busy || !description.trim() || !body.trim()} onClick={() => void save()}>
              Save as new version
            </Button>
          </div>
        </div>
      ) : (
        <p className="text-[13px] text-muted">{readOnlyNote(skill.level)}</p>
      )}
    </div>
  );
}

function CopyDialog({ skill, open, onOpenChange }: { skill: SkillDetail; open: boolean; onOpenChange: (o: boolean) => void }) {
  const router = useRouter();
  const [name, setName] = useState(`${skill.name}-copy`.slice(0, 64));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true);
    setError(null);
    try {
      const made = await copySkill(skill.name, name.trim(), skill.owner_id);
      onOpenChange(false);
      router.push(`/skills/${encodeURIComponent(made.name)}`);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }
  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent className="sm:max-w-md">
        <form onSubmit={submit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle className="text-xl font-semibold">Copy and edit</DialogTitle>
            <DialogDescription>Makes your own copy of {skill.name} that you can change.</DialogDescription>
          </DialogHeader>
          <div>
            <label htmlFor="copy-name" className="mb-1.5 block text-[13px] font-medium text-text">
              Name for your copy
            </label>
            <Input id="copy-name" value={name} maxLength={64} autoComplete="off" onChange={(e) => setName(e.target.value)} />
          </div>
          {error ? (
            <p role="alert" className="text-[13px] text-danger">
              {error}
            </p>
          ) : null}
          <DialogFooter>
            <Button type="button" variant="secondary" disabled={busy} onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={busy || !name.trim()}>
              Copy
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** A skill's page: its text and files, versions, the agents that use it and the switches. A
 *  colleague's skill shared with the person (`?owner=`) is read-only unless shared to edit;
 *  deleting and sharing stay its owner's. */
export function SkillView() {
  return (
    <Suspense fallback={<Skeleton className="mx-auto mt-6 h-72 w-full max-w-[900px] rounded-card" />}>
      <SkillPage />
    </Suspense>
  );
}

function SkillPage() {
  const { name } = useParams<{ name: string }>();
  const owner = useSearchParams().get("owner");
  const router = useRouter();
  const [sharingOpen, setSharingOpen] = useState(false);
  const [skill, setSkill] = useState<SkillDetail | null>(null);
  const [missing, setMissing] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [copying, setCopying] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [viewing, setViewing] = useState<SkillText | null>(null);
  const [update, setUpdate] = useState<UpdateCheck | null>(null);

  const fail = useCallback((e: unknown) => {
    if (e instanceof ApiError && e.status === 404) setMissing(true);
    else setFailed(true);
  }, []);
  /** Re-reads the skill after a change. */
  const load = useCallback(async () => {
    try {
      setSkill(await getSkill(name, owner));
      setViewing(null);
    } catch (e) {
      fail(e);
    }
  }, [name, owner, fail]);
  useEffect(() => {
    let live = true;
    getSkill(name, owner).then(
      (s) => live && setSkill(s),
      (e) => live && fail(e),
    );
    return () => {
      live = false;
    };
  }, [name, owner, attempt, fail]);

  async function run(fn: () => Promise<unknown>, done?: string) {
    setBusy(true);
    try {
      await fn();
      if (done) toast(done);
      await load();
    } catch (e) {
      toast(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  const back = (
    <Link href="/skills" className="inline-flex items-center gap-1 text-[14px] text-muted hover:text-text">
      <ChevronLeft className="size-4" aria-hidden="true" /> Skills
    </Link>
  );

  if (missing)
    return (
      <div className="mx-auto w-full max-w-[900px] pt-6 md:pt-8">
        {back}
        <div className="mt-6">
          <EmptyState icon={CloudOff} title="This skill isn't available" body="It may have been deleted." action={<Button asChild><Link href="/skills">Back to Skills</Link></Button>} />
        </div>
      </div>
    );
  if (failed)
    return (
      <div className="mx-auto w-full max-w-[900px] pt-6 md:pt-8">
        {back}
        <div className="mt-6">
          <EmptyState
            icon={CloudOff}
            title="Can't load this skill"
            body="Check your connection and try again."
            action={<Button onClick={() => { setFailed(false); setAttempt((n) => n + 1); }}>Retry</Button>}
          />
        </div>
      </div>
    );
  if (!skill)
    return (
      <div className="mx-auto w-full max-w-[900px] pt-6 md:pt-8">
        {back}
        <Skeleton className="mt-6 h-72 rounded-card" />
      </div>
    );

  const pendingName = pendingFrom(skill);
  const behind = agentsBehind(skill);
  const editable = isEditable(skill);
  const own = isOwnSkill(skill);
  const by = sharedByLine(skill);
  const theirs = skill.owner_id;

  return (
    <div className="mx-auto flex w-full max-w-[900px] flex-col gap-8 pt-6 md:pt-8">
      <header className="flex flex-col gap-3">
        {back}
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h1 className="text-[28px] leading-tight font-semibold break-words text-text md:text-4xl">{skill.name}</h1>
            <p className="mt-1 text-[14px] text-muted">
              {SOURCE_LABELS[skill.source]} · version {skill.version}
              {skill.source_url ? (
                <>
                  {" · "}
                  <a href={skill.source_url} target="_blank" rel="noreferrer" className="underline underline-offset-2">
                    source link
                  </a>
                </>
              ) : null}
              {skill.license ? ` · ${skill.license}` : ""}
            </p>
            {by ? <p className="mt-1 text-[14px] text-muted">{[by, levelLabel(skill.level)].filter(Boolean).join(" · ")}</p> : null}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {!editable ? (
              <Button variant="secondary" onClick={() => setCopying(true)}>
                Copy and edit
              </Button>
            ) : (
              <>
                {skill.source === "imported" ? (
                  <Button
                    variant="secondary"
                    disabled={busy}
                    onClick={() =>
                      void run(async () => {
                        const r = await checkUpdate(skill.name, theirs);
                        if (r.changed) setUpdate(r);
                        else toast("This skill is up to date.");
                      })
                    }
                  >
                    Check for update
                  </Button>
                ) : null}
                {own ? (
                  <Button variant="secondary" onClick={() => setSharingOpen(true)}>
                    <Share2 aria-hidden="true" /> Share
                  </Button>
                ) : null}
                <Button variant="secondary" onClick={() => setCopying(true)}>
                  Copy and edit
                </Button>
                {own ? (
                  <Button variant="tertiary" onClick={() => setDeleting(true)}>
                    <Trash2 aria-hidden="true" /> Delete
                  </Button>
                ) : null}
              </>
            )}
          </div>
        </div>
      </header>

      {pendingName !== null && skill.pending_token_version !== null ? (
        <div role="status" className="flex flex-wrap items-center justify-between gap-3 rounded-card border border-warning/40 bg-warning/10 px-4 py-3">
          <p className="text-[14px] text-text">
            New version from {pendingName}. Delegate keeps using the version it has until you accept this one.
          </p>
          <Button size="sm" disabled={busy} onClick={() => void run(() => acceptVersion(skill.name, skill.pending_token_version!, theirs), "Delegate uses it now.")}>
            Use this version
          </Button>
        </div>
      ) : null}

      <Editor key={skill.version} skill={skill} onSaved={load} />

      <Block id="sk-use-h" title="Used by" aside={
        behind.length ? (
          <Button
            size="sm"
            disabled={busy}
            onClick={() =>
              void (async () => {
                setBusy(true);
                const r = await updateAllAgents(skill);
                setBusy(false);
                toast(updateAllSummary(r));
                await load();
              })()
            }
          >
            Update all agents
          </Button>
        ) : null
      }>
        {skill.used_by.length ? (
          <ul className="flex flex-col divide-y divide-border rounded-card border border-border bg-surface">
            {skill.used_by.map((u) => (
              <li key={u.agent_id} className="flex items-center justify-between gap-3 px-4 py-3">
                <Link href={`/agents/${u.agent_id}/setup`} className="font-medium text-text underline-offset-2 hover:underline">
                  {u.title}
                </Link>
                <span className="text-[13px] text-muted">
                  {u.version === null ? "latest" : `v${u.version}`}
                  {u.version !== null && u.version < skill.version ? " · newer version available" : ""}
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-muted">{skill.source === "zerolag" ? "Add it to an agent from the agent's Setup." : usedByLine(0)}.</p>
        )}
      </Block>

      <Block id="sk-delegate-h" title="Delegate">
        <label className="flex items-center gap-3 text-[15px] text-text">
          <Switch
            checked={skill.delegate_enabled}
            disabled={busy}
            aria-label="Delegate can use"
            onCheckedChange={(on) => void run(() => setDelegate(skill.name, on, theirs))}
          />
          Delegate can use
        </label>
        {skill.delegate_version ? <p className="text-[13px] text-muted">Delegate uses version {skill.delegate_version}.</p> : null}
      </Block>

      <Block id="sk-versions-h" title="Versions">
        <ul className="flex flex-col divide-y divide-border rounded-card border border-border bg-surface">
          {skill.versions.map((v) => (
            <li key={v.version} className="flex items-center justify-between gap-3 px-4 py-3">
              <span className="text-[14px] text-text">
                Version {v.version} <span className="text-muted">· {authorLabel(v, skill.shared_by)}{v.created_at ? ` · ${new Date(v.created_at).toLocaleDateString()}` : ""}</span>
              </span>
              {v.version !== skill.version ? (
                <Button
                  size="sm"
                  variant="tertiary"
                  aria-label={`View version ${v.version}`}
                  onClick={() => void getSkillVersion(skill.name, v.version, theirs).then(setViewing, (e) => toast(errorMessage(e)))}
                >
                  View
                </Button>
              ) : (
                <span className="text-[13px] text-muted">Current</span>
              )}
            </li>
          ))}
        </ul>
        {viewing ? (
          <div className="rounded-card border border-border bg-surface-muted p-4">
            <div className="mb-2 flex items-center justify-between">
              <p className="text-[13px] font-medium text-text">Version {viewing.version} (read only)</p>
              <Button size="sm" variant="tertiary" onClick={() => setViewing(null)}>
                Close
              </Button>
            </div>
            <p className="text-[13px] text-muted">{viewing.description}</p>
            <pre className="mt-2 max-h-80 overflow-auto font-mono text-[13px] whitespace-pre-wrap text-text">{viewing.body}</pre>
          </div>
        ) : null}
      </Block>

      <CopyDialog key={`copy-${copying}`} skill={skill} open={copying} onOpenChange={setCopying} />
      {own ? <SkillShareDialog name={skill.name} open={sharingOpen} onOpenChange={setSharingOpen} /> : null}
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={`Delete ${skill.name}?`}
        description={deleteNote(skill.used_by.length)}
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          try {
            await deleteSkill(skill.name);
          } catch (e) {
            toast(errorMessage(e));
            return;
          }
          router.push("/skills");
        }}
      />
      <Dialog open={update !== null} onOpenChange={(o) => !o && setUpdate(null)}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle className="text-xl font-semibold">A newer version is at the link</DialogTitle>
            <DialogDescription>
              {update?.description} Saving it adds version {skill.version + 1}. Agents keep their version until you update them.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setUpdate(null)}>
              Not now
            </Button>
            <Button
              disabled={busy}
              onClick={() => {
                const u = update!;
                setUpdate(null);
                void run(
                  () => saveSkill(skill.name, { description: u.description, body: u.body, files: u.files, license: u.license }, false, theirs),
                  "Saved as a new version.",
                );
              }}
            >
              Save as new version
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
