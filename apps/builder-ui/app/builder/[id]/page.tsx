"use client";

// One builder session (ADR 0013 §7, #168): the chat on the left; on the right, the
// draft (YAML, with what each turn changed), the permission review the user confirms,
// the validator's and the tests' results, and publishing with its release.

import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { stringify } from "yaml";
import {
  ApiError,
  type Pending,
  type Release,
  type SessionView,
} from "@/lib/api";
import { changed, diffLines } from "@/lib/diff";
import { explain } from "@/lib/grants";
import { takeMessage } from "@/lib/handoff";
import { Check, ChevronRight, CircleHelp, Eye, PenLine, Send, X } from "lucide-react";
import { AppShell } from "@/components/AppShell";
import { Button, ButtonLink } from "@/components/Button";
import { CodeBlock } from "@/components/CodeBlock";
import { EmptyState } from "@/components/EmptyState";
import { Skeleton } from "@/components/Skeleton";
import { Status } from "@/components/Status";
import { TabPanel, Tabs } from "@/components/Tabs";
import { useToast } from "@/components/Toast";
import { Session, useSession } from "../../session";

export default function BuilderSession() {
  return (
    <Session>
      <AppShell wide>
        <Workspace />
      </AppShell>
    </Session>
  );
}

type Tab = "draft" | "permissions" | "checks" | "publish";

function Workspace() {
  const { id } = useParams<{ id: string }>();
  const { api } = useSession();
  const [view, setView] = useState<SessionView | null>(null);
  const [thinking, setThinking] = useState<number | null>(null); // seconds, while a turn runs
  const [problem, setProblem] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("draft");
  const [pane, setPane] = useState<"chat" | "draft">("chat");

  const load = useCallback(
    () => api.get<SessionView>(`/v1/builder/sessions/${encodeURIComponent(id)}`),
    [api, id],
  );

  // A turn runs durably in the session, whatever happens to this page: look again until
  // the session says it's done (no `pending` message any more).
  const waitForTurn = useCallback(async () => {
    const started = Date.now();
    setThinking(0);
    try {
      for (let i = 0; i < 400; i++) {
        // about 20 minutes, beyond a turn's own limit
        await new Promise((r) => setTimeout(r, 3000));
        setThinking(Math.round((Date.now() - started) / 1000));
        const now = await load().catch(() => null);
        if (now && !now.pending) {
          setView(now);
          return;
        }
      }
      setProblem("The builder is taking unusually long. Reload the page to check on it.");
    } finally {
      setThinking(null);
    }
  }, [load]);

  useEffect(() => {
    load()
      .then((v) => {
        setView(v);
        if (v.pending) void waitForTurn(); // reloaded in the middle of a turn
      })
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, [load, waitForTurn]);

  async function send(text: string) {
    if (!view) return;
    setProblem(null);
    // Show the message at once; the builder's answer follows.
    setView({ ...view, messages: [...view.messages, { role: "user", content: text }] });
    setThinking(0);
    let answer: SessionView | Pending;
    try {
      answer = await api.post<SessionView | Pending>(
        `/v1/builder/sessions/${encodeURIComponent(id)}/messages`,
        { text },
      );
    } catch (err) {
      // The request can fail while the turn goes on (a dropped connection): if the
      // session is working on it, wait for it; otherwise say what went wrong.
      const now = await load().catch(() => null);
      if (now?.pending) {
        setView(now);
        await waitForTurn();
      } else {
        setProblem(err instanceof Error ? err.message : String(err));
        if (now) setView(now);
        setThinking(null);
      }
      return;
    }
    if ("status" in answer && answer.status === "thinking") {
      await waitForTurn(); // past the gateway's budget: the turn carries on
    } else {
      setView(answer as SessionView);
      setThinking(null);
    }
  }

  if (problem && !view) return <p role="alert" className="alert">{problem}</p>;
  if (!view) return <Skeleton label="Loading the session" rows={3} />;

  const open = view.status === "open";
  const tabs = (["draft", "permissions", "checks", "publish"] as Tab[]).map((t) => ({
    id: t,
    label:
      t === "checks" && view.draft ? (
        <>
          {TAB_NAMES[t]} <Badge ok={checksPass(view)} />
        </>
      ) : (
        TAB_NAMES[t]
      ),
  }));
  return (
    <div className="workspace" data-pane={pane}>
      <div className="workspace-head">
        <nav className="crumbs" aria-label="Breadcrumb">
          <a href="/builder">Build</a>
          <ChevronRight size={14} aria-hidden="true" />
          <span aria-current="page">{view.title ?? "New agent"}</span>
        </nav>
        <div className="pane-switch">
          <Tabs
            prefix="pane"
            label="Show"
            tabs={[
              { id: "chat", label: "Conversation" },
              { id: "draft", label: "Draft" },
            ]}
            selected={pane}
            onSelect={(p) => setPane(p as "chat" | "draft")}
          />
        </div>
      </div>
      <section className="chat" aria-label="Conversation" id="pane-panel-chat">
        <h1>{view.title ?? "New agent"}</h1>
        <Messages view={view} thinking={thinking} />
        {problem && (
          <p role="alert" className="alert">
            {problem}
          </p>
        )}
        {open ? (
          <Composer onSend={send} busy={thinking !== null} first={view.turns === 0} />
        ) : (
          <p className="muted">
            This session is {view.status}
            {view.published ? `: ${view.published}` : ""}.
          </p>
        )}
        <p className="muted small num">
          Spent {Number(view.cost_credits).toFixed(2)} of {view.budget_credits} credits.
        </p>
      </section>
      <section className="panel draft-pane" aria-label="The draft" id="pane-panel-draft">
        <Tabs prefix="draft" label="The draft" tabs={tabs} selected={tab} onSelect={(t) => setTab(t as Tab)} />
        <TabPanel prefix="draft" id={tab} selected={tab} className="draft-body">
          {!view.draft ? (
            <EmptyState title="The draft appears here once the builder has what it needs. Describe the agent in the conversation." />
          ) : tab === "draft" ? (
            <Draft view={view} />
          ) : tab === "permissions" ? (
            <Permissions view={view} />
          ) : tab === "checks" ? (
            <Checks view={view} />
          ) : (
            <Publish view={view} onPublished={() => load().then(setView)} />
          )}
        </TabPanel>
      </section>
    </div>
  );
}

const TAB_NAMES: Record<Tab, string> = {
  draft: "Draft",
  permissions: "Permissions",
  checks: "Checks",
  publish: "Publish",
};

function checksPass(view: SessionView): boolean {
  return Boolean(view.results.validation?.ok && view.results.tests?.ok);
}

function Badge({ ok }: { ok: boolean }) {
  return <Status tone={ok ? "ok" : "danger"}>{ok ? "Pass" : "Fix"}</Status>;
}

// --- the chat --------------------------------------------------------------------------------

function Messages({ view, thinking }: { view: SessionView; thinking: number | null }) {
  const pending =
    view.pending && view.messages.at(-1)?.content !== view.pending ? view.pending : null;
  const list = useRef<HTMLOListElement>(null);
  // Keep the newest message in view as the conversation grows.
  useEffect(() => {
    list.current?.scrollTo({ top: list.current.scrollHeight, behavior: "smooth" });
  }, [view.messages.length, pending, thinking !== null]);
  return (
    <ol className="messages" ref={list}>
      {view.messages.length === 0 && (
        <li className="hint">
          For example: “Take a GitHub issue, summarise it in two sentences, and post the
          summary to a Slack channel once a support lead approves it.”
        </li>
      )}
      {view.messages.map((m, i) => (
        <li key={i} className={m.role}>
          <span className="who">{m.role === "user" ? "You" : "Builder"}</span>
          <div className="text">{m.content}</div>
        </li>
      ))}
      {pending && (
        <li className="user">
          <span className="who">You</span>
          <div className="text">{pending}</div>
        </li>
      )}
      {thinking !== null && (
        <li className="builder" aria-busy="true">
          <span className="who">Builder</span>
          <div className="text muted">
            Working on it{thinking > 0 ? ` (${thinking}s)` : ""}: drafting, checking and testing
            the agent. This can take a minute or two.
          </div>
        </li>
      )}
    </ol>
  );
}

function Composer({
  onSend,
  busy,
  first,
}: {
  onSend: (text: string) => void;
  busy: boolean;
  first: boolean;
}) {
  const [text, setText] = useState("");
  // From the home page's describe box: filled in once, never sent until the person presses Send.
  useEffect(() => {
    const handed = takeMessage(sessionStorage);
    if (handed && first) setText(handed);
  }, [first]);
  const submit = () => {
    const t = text.trim();
    if (!t || busy) return;
    setText("");
    onSend(t);
  };
  return (
    <form
      className="composer"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <textarea
        aria-label="Message to the builder"
        value={text}
        maxLength={8000}
        rows={4}
        placeholder={first ? "Describe the agent you want…" : "Answer, or ask for a change…"}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submit();
        }}
        disabled={busy}
      />
      <div className="composer-foot">
        <span className="muted small">{busy ? "" : "⌘ or Ctrl + Enter sends"}</span>
        <Button variant="primary" type="submit" disabled={busy || !text.trim()}>
          <Send size={16} aria-hidden="true" />
          {busy ? "Working…" : "Send"}
        </Button>
      </div>
    </form>
  );
}

// --- the draft, and what each turn changed -------------------------------------------------

function Draft({ view }: { view: SessionView }) {
  const yaml = useMemo(() => stringify(view.draft), [view.draft]);
  const previous = view.history.length >= 2 ? view.history.at(-2) : null;
  const diff = useMemo(
    () => (previous ? diffLines(stringify(previous.draft), yaml) : null),
    [previous, yaml],
  );
  const [showDiff, setShowDiff] = useState(true);
  return (
    <div>
      {diff ? (
        <label className="toggle small">
          <input type="checkbox" checked={showDiff} onChange={(e) => setShowDiff(e.target.checked)} />
          Show what turn {view.history.at(-1)?.turn} changed since turn {previous?.turn} (
          {changed(diff)} lines)
        </label>
      ) : (
        <p className="muted small">The first draft.</p>
      )}
      <CodeBlock code={yaml} language="yaml" label="The draft spec, as YAML">
        {diff && showDiff
          ? diff.map((l, i) => (
              <span key={i} className={`diff-line ${l.kind}`}>
                <span className="diff-gutter" aria-hidden="true">
                  {l.kind === "added" ? "+" : l.kind === "removed" ? "−" : " "}
                </span>
                <span className="sr-only">{l.kind === "added" ? "Added: " : l.kind === "removed" ? "Removed: " : ""}</span>
                {l.text}
                {"\n"}
              </span>
            ))
          : yaml}
      </CodeBlock>
    </div>
  );
}

// --- the permission review -------------------------------------------------------------------

function Permissions({ view }: { view: SessionView }) {
  const sentences = view.grants ? explain(view.grants) : [];
  const review = view.results.permissions;
  return (
    <div>
      <h2>What this agent may do</h2>
      {sentences.length === 0 ? (
        <p>Nothing outside itself: no connectors, events, knowledge or memory.</p>
      ) : (
        <ul className="grants">
          {sentences.map((s, i) => (
            <li key={i} className={s.risk}>
              <span className="grant-kind">
                <RiskIcon risk={s.risk} />
                {RISK_WORD[s.risk]}
              </span>
              <strong>{s.what}</strong>
              <span className="muted">{s.detail}</span>
            </li>
          ))}
        </ul>
      )}
      {review?.explanation && (
        <>
          <h3>In short</h3>
          <p>{review.explanation}</p>
        </>
      )}
      {review?.findings?.some((f) => f.severity !== "info") && (
        <>
          <h3>The reviewer flagged</h3>
          <ul>
            {review.findings
              .filter((f) => f.severity !== "info")
              .map((f, i) => (
                <li key={i}>
                  <strong>{f.about}</strong>: {f.finding}
                </li>
              ))}
          </ul>
        </>
      )}
      {view.results.pruned?.length ? (
        <p className="muted small">
          Removed because no step uses them: {view.results.pruned.join(", ")}.
        </p>
      ) : null}
      <p className="muted small">You confirm these on the Publish tab before anything is published.</p>
    </div>
  );
}

const RISK_WORD = { reads: "Reads", writes: "Writes", unknown: "Unknown" } as const;

function RiskIcon({ risk }: { risk: keyof typeof RISK_WORD }) {
  const Icon = risk === "reads" ? Eye : risk === "writes" ? PenLine : CircleHelp;
  return <Icon size={14} strokeWidth={2.25} aria-hidden="true" />;
}

// --- the validator and the tests -----------------------------------------------------------

function Checks({ view }: { view: SessionView }) {
  const validation = view.results.validation;
  const tests = view.results.tests;
  return (
    <div>
      <h2>
        Validation <Badge ok={Boolean(validation?.ok)} />
      </h2>
      {validation?.ok ? (
        <p>It passes the same strict checks publishing applies.</p>
      ) : (
        <ul className="issues">
          {(validation?.issues ?? []).map((i, n) => (
            <li key={n}>
              <code>{i.path ?? i.code}</code> {i.message}
            </li>
          ))}
        </ul>
      )}
      <h2>
        Its own tests <Badge ok={Boolean(tests?.ok)} />
      </h2>
      {!tests ? (
        <p className="muted">The tests run once the draft passes validation.</p>
      ) : (
        <ul className="tests">
          {tests.results.map((t) => (
            <li key={t.id} className={t.passed ? "ok" : "bad"}>
              {t.passed ? <Check size={14} aria-hidden="true" /> : <X size={14} aria-hidden="true" />}
              <span className="sr-only">{t.passed ? "Passed: " : "Failed: "}</span>
              <code>{t.id}</code>
              {!t.passed && (
                <ul>
                  {t.failures.map((f, i) => (
                    <li key={i}>{f}</li>
                  ))}
                </ul>
              )}
            </li>
          ))}
        </ul>
      )}
      {view.results.repairs?.length ? (
        <>
          <h3>Repairs this turn</h3>
          <ol className="small">
            {view.results.repairs.map((r) => (
              <li key={r.attempt}>
                {r.role.replace("_", " ")}: {r.outcome ?? "…"}
              </li>
            ))}
          </ol>
        </>
      ) : null}
    </div>
  );
}

// --- publishing, then the release ----------------------------------------------------------

function Publish({ view, onPublished }: { view: SessionView; onPublished: () => void }) {
  const { api } = useSession();
  const toast = useToast();
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [published, setPublished] = useState<{ agent_id: string; version: string } | null>(
    view.published ? split(view.published) : null,
  );

  const ready = checksPass(view);
  async function publish() {
    setBusy(true);
    setProblem(null);
    try {
      const done = await api.post<{ agent_id: string; version: string }>(
        `/v1/builder/sessions/${encodeURIComponent(view.id)}/publish`,
        { confirm: view.grants_digest },
      );
      setPublished(done);
      toast("Published");
      onPublished();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && grantsChanged(err.body)) {
        // The permissions changed since this page loaded: show them again. (Any other
        // conflict, such as a version already published, says what it is, below.)
        setProblem("The permissions changed since you reviewed them. Review them again, then publish.");
        setConfirmed(false);
        onPublished();
      } else {
        setProblem(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setBusy(false);
    }
  }

  if (published) return <ReleaseControls agentId={published.agent_id} version={published.version} />;
  return (
    <div>
      <h2>Publish</h2>
      {!ready ? (
        <p>
          Publishing needs a draft that passes validation and its own tests. See the Checks tab,
          or tell the builder what to change.
        </p>
      ) : (
        <>
          <p>
            This publishes <code>{String(view.draft?.id)}</code> version{" "}
            <code>{String(view.draft?.version)}</code>. Publishing runs the same strict checks
            again.
          </p>
          <label className="toggle">
            <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
            I&apos;ve reviewed what this agent may do (the Permissions tab), and it&apos;s what I want.
          </label>
          <Button variant="primary" disabled={!confirmed || busy} onClick={publish}>
            {busy ? "Publishing…" : "Publish"}
          </Button>
        </>
      )}
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
    </div>
  );
}

/** A 409 that means "the permissions changed": it carries the new grants digest. */
function grantsChanged(body: unknown): boolean {
  const error = (body as { error?: { grants_digest?: unknown } } | null)?.error;
  return typeof error?.grants_digest === "string";
}

function split(published: string): { agent_id: string; version: string } {
  const at = published.lastIndexOf("@");
  return { agent_id: published.slice(0, at), version: published.slice(at + 1) };
}

function ReleaseControls({ agentId, version }: { agentId: string; version: string }) {
  const { api } = useSession();
  const [release, setRelease] = useState<Release | null>(null);
  const [percent, setPercent] = useState(10);
  const [problem, setProblem] = useState<string | null>(null);
  const path = `/v1/agents/${encodeURIComponent(agentId)}/release`;

  useEffect(() => {
    api
      .get<Release>(path)
      .then(setRelease)
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, [api, path]);

  async function put(body: Partial<Release>) {
    setProblem(null);
    try {
      const res = await fetchRelease(body);
      setRelease(res);
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    }
  }
  const fetchRelease = (body: Partial<Release>) =>
    api.put<Release>(path, { stable_version: release?.stable_version ?? version, ...body });

  const live = release?.stable_version === version;
  const canary = release?.canary_version === version;
  return (
    <div>
      <h2>Published</h2>
      <p>
        <code>
          {agentId}@{version}
        </code>{" "}
        is published.
      </p>
      {release && (
        <p>
          {live
            ? "It's the stable version: new runs get it."
            : canary
              ? `It's the canary: ${release.canary_percent}% of new runs get it; the rest get ${release.stable_version}.`
              : `New runs get ${release.stable_version}.`}
        </p>
      )}
      {release && !live && (
        <div className="release">
          <Button variant="primary" onClick={() => put({ stable_version: version, canary_version: null, canary_percent: 0 })}>
            Make it stable
          </Button>
          <span>or try it on</span>
          <input
            type="number"
            min={1}
            max={99}
            value={percent}
            aria-label="Canary share, in percent"
            onChange={(e) => setPercent(Number(e.target.value))}
          />
          <span>% of runs first</span>
          <Button onClick={() => put({ canary_version: version, canary_percent: percent })}>
            Start a canary
          </Button>
        </div>
      )}
      {problem && <p role="alert">{problem}</p>}
      <div className="actions">
        <ButtonLink variant="primary" href={`/agents/${encodeURIComponent(agentId)}`}>
          Run it
        </ButtonLink>
        <ButtonLink variant="quiet" href="/">
          See all agents
        </ButtonLink>
      </div>
    </div>
  );
}
