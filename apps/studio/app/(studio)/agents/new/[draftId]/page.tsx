"use client";

import { Suspense, useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { notFound, useParams, useSearchParams } from "next/navigation";
import { ArrowLeft, CloudOff } from "lucide-react";
import { toast } from "sonner";
import { ApiError, errorMessage } from "@/lib/api";
import {
  SKIP_REPLY,
  advanceDraft,
  approvePrd,
  deployProject,
  getBuild,
  getDraft,
  getProjectDeployment,
  getTeamBuild,
  rebuild,
  retryTeamBuild,
  takeQueuedMessage,
  type Build,
  type Draft,
  type DraftMessage,
  type ModelTierName,
  type TeamBuild,
} from "@/lib/data";
import { DESKTOP, useMediaQuery } from "@/lib/use-media-query";
import { ConversationLeave } from "@/components/studio/agent-header";
import { Composer } from "@/components/studio/composer";
import { Conversation, useReveal } from "@/components/studio/conversation";
import { PlanCard, PrdPanel } from "@/components/studio/prd-panel";
import { EmptyState } from "@/components/studio/empty-state";
import { LogoMark } from "@/components/studio/logo";
import { BuildProgress } from "@/components/studio/build-progress";
import { TeamBuildProgress, approvedFooter, teamMemberNote } from "@/components/studio/team-build";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { prdPanelOpen } from "@/components/studio/prd-open";
import { askPrefill } from "@/lib/builder-ask";
import { BUILT_CHANGE_PLACEHOLDER, canChat, changeCard, deployCard, deployEnd, type DeployEnd } from "@/lib/agent-change";
import { EMPLOYEE_ACTIVE_NOTE, EMPLOYEE_CHANGE_PLACEHOLDER, OWNER_PUTS_LIVE, isActiveEmployeePlan } from "@/lib/employees";

const FAILED = "Something went wrong — try again.";
const BUILD_LOST = "Can't reach Zerolag right now. The build keeps going on our side.";

const CHAT_PLACEHOLDER = "Message Zerolag…";
const CHANGES_PLACEHOLDER = "What should change?";
const APPROVED_PLACEHOLDER = "This plan is approved.";

/** A turn whose reply hasn't landed (e.g. after a refresh mid-turn) is polled for this long. */
const POLL_MS = 1500;
const POLL_LIMIT_MS = 120_000;
/** Failed polls in a row (other than 401/404) that are retried before offering Retry. */
const POLL_RETRIES = 2;
const STILL_WORKING = "Still working — refresh in a moment.";

const detailOf = (e: unknown) => errorMessage(e, FAILED);

function Header({ title, share }: { title: string; share?: ReactNode }) {
  return (
    <header className="flex items-center gap-2 pb-2">
      <Link
        href="/agents"
        aria-label="Back to AI employees"
        className="-ml-2 flex size-9 items-center justify-center rounded-button text-text transition-colors duration-150 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
      >
        <ArrowLeft className="size-4" aria-hidden="true" />
      </Link>
      <h1 className="min-w-0 flex-1 truncate text-xl font-semibold text-text">{title}</h1>
      {share}
    </header>
  );
}

function EmptyConversation() {
  return (
    <div className="flex flex-col items-center px-4 pt-[12vh] text-center">
      <span className="flex size-12 items-center justify-center rounded-full bg-primary-soft">
        <LogoMark />
      </span>
      <h2 className="mt-4 text-xl font-semibold text-text">What would you like to build?</h2>
      <p className="mt-1 max-w-md text-[15px] text-muted">
        Describe the agent in plain English. I&apos;ll ask a few questions, then show you the plan before I build it.
      </p>
    </div>
  );
}

/** The plan is still being written: the conversation is open. */
const conversing = (d: Draft) => d.status === "conversing" || d.status === "prd";

/** The person's last message has no reply yet: a turn is (or was) running on the server. */
const awaitingReply = (d: Draft) => (conversing(d) || d.hasReadyBuild) && d.messages.at(-1)?.role === "user";

/** A failure that says nothing about whether the server got the message: a 5xx (e.g. the
 *  proxy timing out on a long turn) or no response at all. */
const unknownOutcome = (e: unknown) => !(e instanceof ApiError) || e.status >= 500;

/** The server has stored `text` as a new message since the draft had `before` messages. */
const stored = (d: Draft, text: string, before: number) =>
  d.messages.length > before && d.messages.findLast((m) => m.role === "user")?.text === text;

function DraftView({
  initial,
  firstMessage,
  ask = "",
  onLost,
}: {
  initial: Draft;
  firstMessage: string | null;
  /** text the composer starts with (`?ask=`, e.g. a builder request); never sent by itself */
  ask?: string;
  /** the project can't be read any more (404) or the API is unreachable */
  onLost: (why: "missing" | "failed") => void;
}) {
  const [draft, setDraft] = useState(initial);
  /** the message being sent, shown at once while the builder works */
  const [sending, setSending] = useState<DraftMessage | null>(null);
  const [polling, setPolling] = useState(() => awaitingReply(initial));
  /** polling hit its limit while the server still had no reply */
  const [stalled, setStalled] = useState(false);
  /** plan version the reader closed; the panel opens again for a newer one */
  const [closedFor, setClosedFor] = useState<number | null>(null);
  const [viewing, setViewing] = useState(false);
  /** the latest build, polled while it runs */
  const [build, setBuild] = useState<Build | null>(initial.build);
  /** polling the build failed a few times in a row */
  const [buildLost, setBuildLost] = useState(false);
  const [retrying, setRetrying] = useState(false);
  /** a team lead's latest team build (owner only), polled while it runs */
  const [teamBuild, setTeamBuild] = useState<TeamBuild | null>(null);
  const [teamRetrying, setTeamRetrying] = useState(false);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const focusComposerOnClose = useRef(false);
  const inFlight = useRef(false);
  const desktop = useMediaQuery(DESKTOP);
  const messages = sending ? [...draft.messages, sending] : draft.messages;
  const { firstUnseen, streaming, markSeen } = useReveal(messages);

  const prd = draft.prd;
  /** a change to a built agent waits for approval, like a plan under review */
  const changeWaiting = draft.change?.phase === "waiting";
  const reviewing = draft.status === "prd" || changeWaiting;
  const approved = !conversing(draft) && !changeWaiting;
  /** a built chat, io or task agent: a message plans a change to it */
  const builtChat = canChat(draft);
  const changePhase = draft.change?.phase;
  /** an approved AI employee: no build; a message plans a change (a new version to approve) */
  const employeeActive = isActiveEmployeePlan(draft);
  const employeePlan = prd?.template === "employee";
  /** helper mode: a collaborator plans a change to an AI employee; only the owner puts it live */
  const ownerPutsLive = employeePlan && draft.access?.role === "collaborator";
  /** a lead with a team (Level 9): one approval builds its new members, then starts it */
  const teamLead = employeePlan && !!prd?.team;
  const owner = (draft.access?.role ?? "owner") === "owner";
  /** a member drafted in a lead's team plan, not built yet: approved only with its team */
  const draftedMember = !!draft.teamLead && conversing(draft);
  /** what follows an approved plan besides the team panel: the employee note, the build, or nothing */
  const afterApproval = approvedFooter({
    approved,
    employee: employeePlan,
    teamLead,
    // a collaborator can't read the team build: the lead's own status says whether it runs
    teamBuild: owner ? (teamBuild?.status ?? null) : draft.status === "building" ? null : "ready",
    status: draft.status,
  });
  /** a single agent's build runs (a team lead's team build is polled on its own) */
  const building = !teamLead && (build ? build.status === "building" : draft.status === "building");
  const thinking = !!sending || polling;
  const panelOpen =
    !!prd &&
    prdPanelOpen({
      reviewing,
      streaming,
      version: prd.version,
      closedFor,
      viewing,
      // a newer version only comes from a change request on a plan already shown
      shownVersion: prd.version > 1 ? prd.version - 1 : null,
    });

  const before = draft.messages.length;
  /** Sends one message. On an API error: the detail as a toast, false so the text comes back. */
  const send = useCallback(
    async (text: string): Promise<boolean> => {
      if (inFlight.current) return false;
      inFlight.current = true;
      setStalled(false);
      setSending({ id: `local-${Date.now()}`, role: "user", text });
      try {
        const next = await advanceDraft(initial.id, text);
        setDraft(next);
        setViewing(false);
        return true;
      } catch (e) {
        if (unknownOutcome(e)) {
          // The message may have reached the server, whose turn runs on: show what it has.
          const now = await getDraft(initial.id).catch(() => null);
          if (now && stored(now, text, before)) {
            setDraft(now);
            setViewing(false);
            if (awaitingReply(now)) setPolling(true);
            return true;
          }
        }
        toast(detailOf(e));
        return false;
      } finally {
        inFlight.current = false;
        setSending(null);
      }
    },
    [initial.id, before],
  );

  // A description typed on Home arrives here, so it's sent with the conversation in view.
  const sentFirst = useRef(false);
  useEffect(() => {
    if (!firstMessage || sentFirst.current) return;
    sentFirst.current = true;
    void send(firstMessage);
  }, [firstMessage, send]);

  // After a refresh mid-turn, wait for the server's reply instead of offering a send that would be refused.
  useEffect(() => {
    if (!polling) return;
    let live = true;
    const started = Date.now();
    let failures = 0;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await getDraft(initial.id);
        if (!live) return;
        failures = 0;
        if (!awaitingReply(next)) {
          setDraft(next);
          setPolling(false);
          return;
        }
      } catch (e) {
        if (!live) return;
        // a 401 is already on its way to sign-in
        if (e instanceof ApiError && e.status === 401) return;
        const missing = e instanceof ApiError && e.status === 404;
        // a blip (a restart, a dropped connection) is retried a couple of times
        if (missing || ++failures > POLL_RETRIES) {
          setPolling(false);
          onLost(missing ? "missing" : "failed");
          return;
        }
      }
      if (!live) return;
      if (Date.now() - started > POLL_LIMIT_MS) {
        setPolling(false);
        setStalled(true);
      } else timer = setTimeout(tick, POLL_MS);
    };
    timer = setTimeout(tick, POLL_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [polling, initial.id, onLost]);

  // While the build runs, its stages and case results are polled from the server, so a
  // reload (or another tab) shows the same live progress.
  const watching = building && !buildLost;
  useEffect(() => {
    if (!watching) return;
    let live = true;
    let failures = 0;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await getBuild(initial.id);
        if (!live) return;
        failures = 0;
        setBuild(next);
        if (next.status !== "building") {
          // the project's own status moves with the build
          const now = await getDraft(initial.id).catch(() => null);
          if (live && now) setDraft(now);
          return;
        }
      } catch (e) {
        if (!live) return;
        if (e instanceof ApiError && e.status === 401) return;
        if (e instanceof ApiError && e.status === 404) {
          onLost("missing");
          return;
        }
        if (++failures > POLL_RETRIES) {
          setBuildLost(true);
          return;
        }
      }
      if (live) timer = setTimeout(tick, POLL_MS);
    };
    timer = setTimeout(tick, POLL_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [watching, initial.id, onLost]);

  // A change that builds or is checked moves on its own: the draft is polled until it settles.
  useEffect(() => {
    if ((changePhase !== "building" && changePhase !== "checking") || watching) return;
    let live = true;
    const timer = setInterval(() => {
      getDraft(initial.id).then(
        (now) => {
          if (!live) return;
          setDraft(now);
          setBuild(now.build);
        },
        () => {},
      );
    }, POLL_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [changePhase, watching, initial.id]);

  // A team lead's team build: read once (404: none yet), then polled while it runs.
  const teamBuilding = teamLead && owner && (draft.status === "building" || teamBuild?.status === "building");
  useEffect(() => {
    if (!teamLead || !owner) return;
    let live = true;
    let failures = 0;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await getTeamBuild(initial.id);
        if (!live) return;
        failures = 0;
        setTeamBuild(next);
        if (next.status !== "building") {
          // the lead's status, its conversation's team message and the members' readiness move with it
          const now = await getDraft(initial.id).catch(() => null);
          if (live && now) setDraft(now);
          return;
        }
      } catch (e) {
        if (!live) return;
        if (e instanceof ApiError && (e.status === 401 || e.status === 403)) return;
        if (e instanceof ApiError && e.status === 404) {
          // no team build yet; one just approved shows up in a moment
          if (!teamBuilding) return;
        } else if (++failures > POLL_RETRIES) return;
      }
      if (live && teamBuilding) timer = setTimeout(tick, POLL_MS);
    };
    void tick();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [teamLead, owner, teamBuilding, initial.id]);

  const teamRetryFlight = useRef(false);
  /** Try again on a failed team build: resumes at the member that failed. */
  async function retryTeam() {
    if (teamRetryFlight.current) return;
    teamRetryFlight.current = true;
    setTeamRetrying(true);
    try {
      setTeamBuild(await retryTeamBuild(draft.id));
      const now = await getDraft(draft.id).catch(() => null);
      if (now) setDraft(now);
    } catch (e) {
      toast(detailOf(e));
      getTeamBuild(draft.id).then(setTeamBuild, () => {});
    } finally {
      teamRetryFlight.current = false;
      setTeamRetrying(false);
    }
  }

  /** the deploy of the change: running, or ended without finishing; null before one starts */
  const [deployState, setDeployState] = useState<"deploying" | DeployEnd | null>(null);
  /** the server accepted the deploy: only then is the deployment it reports this deploy's */
  const [deployAccepted, setDeployAccepted] = useState(false);
  const deployFlight = useRef(false);
  /** whether the agent was live when this deploy started: a failed redeploy can take it down */
  const [deployedAtStart, setDeployedAtStart] = useState(false);
  const wasDeployed = deployState ? deployedAtStart : (draft.change?.deployed ?? false);
  /** Starts the deploy; its image build and container swap go on server side, so it's polled. */
  async function deployChange() {
    if (deployFlight.current) return;
    deployFlight.current = true;
    setDeployedAtStart(wasDeployed);
    setDeployState("deploying");
    try {
      await deployProject(draft.id);
      setDeployAccepted(true);
    } catch (e) {
      toast(detailOf(e));
      setDeployState(null);
      deployFlight.current = false;
    }
  }

  useEffect(() => {
    if (!deployAccepted) return;
    let live = true;
    let failures = 0;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const dep = await getProjectDeployment(initial.id);
        if (!live) return;
        failures = 0;
        if (dep.status !== "deploying") {
          const now = await getDraft(initial.id).catch(() => null);
          if (!live) return;
          if (now) setDraft(now);
          deployFlight.current = false;
          setDeployAccepted(false);
          setDeployState(deployEnd(dep));
          return;
        }
      } catch {
        if (!live) return;
        if (++failures > POLL_RETRIES) {
          deployFlight.current = false;
          setDeployAccepted(false);
          setDeployState(null);
          return;
        }
      }
      timer = setTimeout(tick, POLL_MS);
    };
    timer = setTimeout(tick, POLL_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [deployAccepted, initial.id]);

  // Deploying is owner-only: a collaborator's card never offers Deploy or Redeploy.
  const canDeploy = (draft.access?.role ?? "owner") === "owner";
  const card = deployState ? deployCard(deployState, wasDeployed) : changeCard(draft.change, canDeploy);

  const retryFlight = useRef(false);
  /** Try again (or a first build of a plan approved before builds existed). */
  async function buildAgain() {
    if (retryFlight.current) return;
    retryFlight.current = true;
    setRetrying(true);
    try {
      const next = await rebuild(draft.id);
      setDraft(next);
      setBuild(next.build);
    } catch (e) {
      toast(detailOf(e));
      // e.g. already building in another tab: show what the server has
      const now = await getDraft(draft.id).catch(() => null);
      if (now) {
        setDraft(now);
        setBuild(now.build);
      }
    } finally {
      retryFlight.current = false;
      setRetrying(false);
    }
  }

  function answer(optionId: string) {
    const q = draft.messages.findLast((m) => m.question && m.question.answer === undefined)?.question;
    const label = q?.options.find((o) => o.id === optionId)?.label ?? optionId;
    return send(label);
  }

  function closePanel() {
    if (prd) setClosedFor(prd.version);
    setViewing(false);
  }

  function requestChanges() {
    if (desktop) {
      composerRef.current?.focus();
    } else {
      focusComposerOnClose.current = true;
      closePanel();
    }
  }

  async function approve(tierOverride?: ModelTierName): Promise<boolean> {
    try {
      const next = await approvePrd(draft.id, tierOverride);
      setClosedFor(next.prd?.version ?? null);
      setViewing(false);
      setDraft(next);
      setBuild(next.build);
      return true;
    } catch (e) {
      toast(detailOf(e));
      // the plan may have moved on (e.g. approved in another tab): show what the server has
      getDraft(draft.id).then(
        (now) => {
          setDraft(now);
          setBuild(now.build);
        },
        () => {},
      );
      return false;
    }
  }

  const placeholder = employeeActive
    ? EMPLOYEE_CHANGE_PLACEHOLDER
    : builtChat && approved
      ? BUILT_CHANGE_PLACEHOLDER
      : approved
      ? APPROVED_PLACEHOLDER
      : reviewing
        ? CHANGES_PLACEHOLDER
        : CHAT_PLACEHOLDER;

  return (
    <div className="-mb-8 flex h-[calc(100dvh-3.5rem)] flex-col">
      <Header
        title={prd?.name ?? "New agent"}
        share={<ConversationLeave projectId={draft.id} name={prd?.name ?? "this agent"} access={draft.access} />}
      />
      <div className="flex min-h-0 flex-1 gap-6">
        <div className="flex min-w-0 flex-1 flex-col">
          <Conversation
            messages={messages}
            firstUnseen={firstUnseen}
            markSeen={markSeen}
            busy={thinking || streaming}
            thinking={thinking}
            onAnswer={answer}
            onSkip={() => send(SKIP_REPLY)}
            empty={<EmptyConversation />}
            footer={
              prd && !thinking ? (
                <div className="flex flex-col gap-4 pl-11">
                  <PlanCard
                    prd={prd}
                    approved={approved}
                    onOpen={() => {
                      setClosedFor(null);
                      setViewing(true);
                    }}
                  />
                  {teamLead && owner && (teamBuild || draft.status === "building") ? (
                    <TeamBuildProgress
                      leadId={draft.id}
                      leadName={prd.name}
                      build={teamBuild}
                      team={draft.team}
                      starting={draft.status === "building"}
                      onRetry={retryTeam}
                      retrying={teamRetrying}
                    />
                  ) : null}
                  {draftedMember && draft.teamLead ? (
                    <div role="status" className="flex flex-wrap items-center gap-3 text-[15px] text-muted">
                      <span>{teamMemberNote(draft.teamLead.name)}</span>
                      <Button variant="secondary" size="sm" asChild>
                        <Link href={`/agents/new/${draft.teamLead.id}`}>Open the team plan</Link>
                      </Button>
                    </div>
                  ) : null}
                  {afterApproval === "employee-note" ? (
                    <div role="status" className="flex flex-wrap items-center gap-3 text-[15px] text-muted">
                      <span>{EMPLOYEE_ACTIVE_NOTE}</span>
                      <Button variant="secondary" size="sm" asChild>
                        <Link href={`/agents/${draft.id}`}>Open its workspace</Link>
                      </Button>
                    </div>
                  ) : afterApproval === "build" ? (
                    <BuildProgress
                      projectId={draft.id}
                      build={build}
                      starting={draft.status === "building"}
                      onRetry={buildAgain}
                      retrying={retrying}
                    />
                  ) : null}
                  {card ? (
                    <div
                      role="status"
                      className="flex flex-col gap-2 rounded-card border border-border bg-surface p-4 text-[15px] text-text"
                    >
                      <span className={card.tone === "problem" ? "font-medium" : undefined}>{card.text}</span>
                      {card.lines.length ? (
                        <ul className="list-disc pl-5 text-muted">
                          {card.lines.map((l) => (
                            <li key={l}>{l}</li>
                          ))}
                        </ul>
                      ) : null}
                      {card.action === "redeploy" || card.action === "deploy" ? (
                        <div>
                          <Button size="sm" onClick={deployChange}>
                            {card.action === "redeploy" ? "Redeploy" : "Deploy"}
                          </Button>
                        </div>
                      ) : null}
                      {card.action === "fix" ? (
                        <div>
                          <Button variant="secondary" size="sm" onClick={() => composerRef.current?.focus()}>
                            Tell me what to fix
                          </Button>
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                  {buildLost ? (
                    <div role="status" className="flex flex-wrap items-center gap-3 text-[13px] text-muted">
                      <span>{BUILD_LOST}</span>
                      <Button variant="secondary" size="sm" onClick={() => setBuildLost(false)}>
                        Retry
                      </Button>
                    </div>
                  ) : null}
                </div>
              ) : null
            }
          />
          <div className="pt-2 pb-[max(1rem,env(safe-area-inset-bottom))]">
            {stalled ? (
              <p role="status" className="mx-auto mb-2 w-full max-w-[820px] text-[13px] text-muted">
                {STILL_WORKING}
              </p>
            ) : null}
            <Composer
              variant="inline"
              skills
              inputRef={composerRef}
              className="mx-auto w-full max-w-[820px]"
              placeholder={placeholder}
              autoFocus
              busy={thinking || streaming}
              disabled={approved && !employeeActive && !builtChat}
              initialValue={approved && !employeeActive && !builtChat ? "" : ask}
              onSubmit={send}
            />
          </div>
        </div>
        {prd ? (
          <PrdPanel
            prd={prd}
            agentId={draft.id}
            knowledgeMissing={draft.knowledgeMissing}
            open={panelOpen}
            onClose={closePanel}
            onApprove={reviewing ? approve : null}
            approvedBy={
              draftedMember && draft.teamLead
                ? teamMemberNote(draft.teamLead.name)
                : ownerPutsLive
                  ? OWNER_PUTS_LIVE
                  : undefined
            }
            team={draft.team}
            onRequestChanges={requestChanges}
            onCloseAutoFocus={(e) => {
              if (!focusComposerOnClose.current) return;
              focusComposerOnClose.current = false;
              e.preventDefault();
              composerRef.current?.focus();
            }}
          />
        ) : null}
      </div>
    </div>
  );
}

type Loaded = { id: string } & ({ draft: Draft; first: string | null } | { missing: true } | { failed: true });

export default function Page() {
  // `?ask=` is read on the client: the rest of the page doesn't wait for it
  return (
    <Suspense>
      <DraftPage />
    </Suspense>
  );
}

function DraftPage() {
  const { draftId } = useParams<{ draftId: string }>();
  const ask = askPrefill(useSearchParams());
  const [state, setState] = useState<Loaded | null>(null);
  const [attempt, setAttempt] = useState(0);
  const onLost = useCallback(
    (why: "missing" | "failed") =>
      setState(why === "missing" ? { id: draftId, missing: true } : { id: draftId, failed: true }),
    [draftId],
  );

  useEffect(() => {
    let live = true;
    getDraft(draftId).then(
      (draft) => {
        // taken only once the project is known to be the reader's
        if (live) setState({ id: draftId, draft, first: takeQueuedMessage(draftId) });
      },
      (e) => {
        if (!live) return;
        if (e instanceof ApiError && e.status === 404) setState({ id: draftId, missing: true });
        else if (!(e instanceof ApiError && e.status === 401)) setState({ id: draftId, failed: true });
      },
    );
    return () => {
      live = false;
    };
  }, [draftId, attempt]);


  if (!state || state.id !== draftId) {
    return (
      <div className="flex flex-col gap-4" aria-busy="true">
        <span className="sr-only">Loading the conversation…</span>
        <Skeleton className="h-7 w-40" />
        <Skeleton className="mx-auto h-24 w-full max-w-[820px] rounded-card" />
      </div>
    );
  }
  if ("failed" in state) {
    return (
      <div>
        <Header title="New agent" />
        <div className="mx-auto mt-8 max-w-[820px]">
          <EmptyState
            icon={CloudOff}
            title="Can't reach Zerolag right now"
            body="Your conversation is saved. Check your connection and try again."
            action={
              <Button
                onClick={() => {
                  setState(null);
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
  }
  if ("missing" in state) notFound();
  return <DraftView key={state.draft.id} initial={state.draft} firstMessage={state.first} ask={ask} onLost={onLost} />;
}
