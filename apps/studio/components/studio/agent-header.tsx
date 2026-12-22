"use client";

import { useState, type ReactNode } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowLeft,
  Copy,
  FlaskConical,
  LogOut,
  MessageSquare,
  MoreHorizontal,
  Pause,
  Play,
  Rocket,
  Share2,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { canCopy, leaveProject, setAgentStatus, type Agent, type ProjectAccess, type ProjectAgent } from "@/lib/data";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useRefreshAgent } from "./agent-context";
import { StatusChip } from "./status-chip";
import { ProjectStatusChip } from "./agent-row";
import { ConfirmDialog } from "./confirm-dialog";
import { useSession } from "./session";
import { MakeCopyButton } from "./make-copy";
import { ShareDialog } from "./share-dialog";

export function BackToAgents() {
  return (
    <Link
      href="/agents"
      aria-label="Back to AI employees"
      className="mt-0.5 flex size-9 shrink-0 items-center justify-center rounded-button text-text transition-colors duration-150 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
    >
      <ArrowLeft className="size-5" aria-hidden="true" />
    </Link>
  );
}

export function AgentTitle({ name, chip, description }: { name: string; chip: ReactNode; description: string }) {
  return (
    <div className="min-w-0 flex-1">
      <div className="flex min-w-0 items-center gap-3">
        <Tooltip>
          <TooltipTrigger asChild>
            <h1 className="min-w-0 truncate text-2xl leading-9 font-semibold text-text md:text-[28px]">{name}</h1>
          </TooltipTrigger>
          <TooltipContent side="bottom" align="start">
            {name}
          </TooltipContent>
        </Tooltip>
        {chip}
      </div>
      <p className="mt-1 text-[15px] text-muted">{description}</p>
    </div>
  );
}

/** Sharing in an agent's header: Share for its owner; who shared it, and Leave, for a collaborator
 *  or co-editor. */
export function SharingActions({
  access,
  onShare,
  onLeave,
}: {
  access: ProjectAccess | undefined;
  onShare: () => void;
  onLeave: () => void;
}) {
  if (access && access.role !== "owner") {
    return (
      <>
        <span className="max-w-[260px] truncate text-[13px] text-muted">{`Shared by ${access.ownerEmail}`}</span>
        <Button variant="secondary" onClick={onLeave}>
          <LogOut aria-hidden="true" /> Leave
        </Button>
      </>
    );
  }
  return (
    <Button variant="secondary" onClick={onShare}>
      <Share2 aria-hidden="true" /> Share
    </Button>
  );
}

/** Leaving an agent shared with you: the confirm state and the call, then back to the agents list. */
export function useLeave(projectId: string, name: string, role: ProjectAccess["role"] = "collaborator") {
  const router = useRouter();
  const me = useSession();
  const [leaving, setLeaving] = useState(false);
  async function leave() {
    try {
      await leaveProject(projectId, role, me.id);
    } catch (e) {
      toast(errorMessage(e, "Zerolag couldn't take you off this agent — try again."));
      return;
    }
    toast(`You left ${name}`);
    router.push("/agents");
  }
  return { leaving, setLeaving, leave };
}

/** Who shared the agent, and Leave: shown to a collaborator only (the owner sees nothing). */
export function ConversationSharing({ access, onLeave }: { access: ProjectAccess | undefined; onLeave: () => void }) {
  if (!access || access.role === "owner") return null;
  return <SharingActions access={access} onShare={() => {}} onLeave={onLeave} />;
}

/** The builder conversation's sharing line for a collaborator, with the leave confirmation. */
export function ConversationLeave({
  projectId,
  name,
  access,
}: {
  projectId: string;
  name: string;
  access: ProjectAccess | undefined;
}) {
  const { leaving, setLeaving, leave } = useLeave(projectId, name, access?.role);
  if (!access || access.role === "owner") return null;
  return (
    <div className="flex shrink-0 items-center gap-2">
      <ConversationSharing access={access} onLeave={() => setLeaving(true)} />
      <ConfirmDialog
        open={leaving}
        onOpenChange={setLeaving}
        title={`Leave ${name}?`}
        description="You'll no longer see or change this agent. Its owner can invite you again."
        confirmLabel="Leave"
        destructive
        onConfirm={leave}
      />
    </div>
  );
}

/**
 * The header of an agent Zerolag built from a real project. Its Test and Deploy tabs are real;
 * its actions are sharing and back to its conversation. (An AI employee has its own header.)
 */
export function ProjectAgentHeader({ agent, project }: { agent: Agent; project: ProjectAgent }) {
  const router = useRouter();
  const me = useSession();
  const [sharing, setSharing] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const access = project.draft.access;

  async function leave() {
    try {
      await leaveProject(project.draft.id, access?.role ?? "collaborator", me.id);
    } catch (e) {
      toast(errorMessage(e, "Zerolag couldn't take you off this agent — try again."));
      return;
    }
    toast(`You left ${agent.name}`);
    router.push("/agents");
  }

  return (
    <header className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
      <div className="flex min-w-0 items-start gap-3">
        <BackToAgents />
        <AgentTitle
          name={agent.name}
          chip={<ProjectStatusChip status={project.draft.status} className="shrink-0" />}
          description={agent.description}
        />
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-2 pl-12 lg:pl-0">
        <SharingActions access={access} onShare={() => setSharing(true)} onLeave={() => setLeaving(true)} />
        {canCopy(access?.role ?? "owner") ? <MakeCopyButton projectId={project.draft.id} /> : null}
        <Button variant="secondary" asChild>
          <Link href={`/agents/new/${agent.id}`}>
            <MessageSquare aria-hidden="true" /> Open conversation
          </Link>
        </Button>
      </div>
      {access && access.role !== "owner" ? (
        <ConfirmDialog
          open={leaving}
          onOpenChange={setLeaving}
          title={`Leave ${agent.name}?`}
          description="You'll no longer see or change this agent. Its owner can invite you again."
          confirmLabel="Leave"
          destructive
          onConfirm={leave}
        />
      ) : (
        <ShareDialog
          projectId={project.draft.id}
          title={agent.name}
          open={sharing}
          onOpenChange={setSharing}
          usable={canShareForUse(project)}
        />
      )}
    </header>
  );
}

export function AgentHeader({ agent }: { agent: Agent }) {
  const [confirmDelete, setConfirmDelete] = useState(false);
  const refresh = useRefreshAgent();
  const paused = agent.status === "paused";
  // Only a live agent can be paused; resuming always returns it to Active. Drafts and
  // agents needing attention would be misstated by either action.
  const canToggle = paused || agent.status === "active";
  const base = `/agents/${agent.id}`;

  async function share() {
    try {
      await navigator.clipboard.writeText(window.location.href);
      toast("Link copied");
    } catch {
      toast("Couldn't copy the link. Copy it from the address bar.");
    }
  }

  return (
    <>
      <header className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
        <div className="flex min-w-0 items-start gap-3">
          <BackToAgents />
          <AgentTitle
            name={agent.name}
            chip={<StatusChip status={agent.status} className="shrink-0" />}
            description={agent.description}
          />
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2 pl-12 lg:pl-0">
          <Button variant="secondary" onClick={share}>
            <Share2 aria-hidden="true" /> Share
          </Button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="secondary" size="icon" aria-label="More actions">
                <MoreHorizontal aria-hidden="true" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={() => toast("Sample agents can't be duplicated. Nothing was copied.")}>
                <Copy aria-hidden="true" /> Duplicate
              </DropdownMenuItem>
              {canToggle ? (
                <DropdownMenuItem
                  onSelect={async () => {
                    await setAgentStatus(agent.id, paused ? "active" : "paused");
                    await refresh();
                    toast(paused ? "Agent resumed" : "Agent paused");
                  }}
                >
                  {paused ? <Play aria-hidden="true" /> : <Pause aria-hidden="true" />} {paused ? "Resume" : "Pause"}
                </DropdownMenuItem>
              ) : null}
              <DropdownMenuSeparator />
              <DropdownMenuItem variant="destructive" onSelect={() => setConfirmDelete(true)}>
                <Trash2 aria-hidden="true" /> Delete
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          <Button variant="secondary" asChild>
            <Link href={`${base}/try`}>
              <FlaskConical aria-hidden="true" /> Try
            </Link>
          </Button>
          <Button asChild>
            <Link href={`${base}/deploy`}>
              <Rocket aria-hidden="true" /> Deploy
            </Link>
          </Button>
        </div>
      </header>

      <Dialog open={confirmDelete} onOpenChange={setConfirmDelete}>
        <DialogContent role="alertdialog" className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle className="text-xl font-semibold">Delete this agent?</DialogTitle>
            <DialogDescription className="break-words">
              {agent.name} and its test history would be removed. Sample agents can&apos;t be deleted, so nothing is removed
              here.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setConfirmDelete(false)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              onClick={() => {
                setConfirmDelete(false);
                toast("Sample agents can't be deleted. Nothing was removed.");
              }}
            >
              Delete agent
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

/** A built chat or io agent: its owner may share it with the organisation, for people to try
 *  (each in their own test session). Task agents can't be shared for use yet. */
export function canShareForUse(project: ProjectAgent): boolean {
  const template = project.draft.prd?.template ?? "chat";
  return project.draft.status === "ready" && project.build?.status === "ready" && (template === "chat" || template === "io");
}
