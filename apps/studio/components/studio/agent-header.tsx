"use client";

import { useState, type ReactNode } from "react";
import Link from "next/link";
import {
  ArrowLeft,
  Copy,
  FlaskConical,
  MessageSquare,
  MoreHorizontal,
  Pause,
  Play,
  Rocket,
  Share2,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import { setAgentStatus, type Agent, type ProjectAgent } from "@/lib/data";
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

function BackToAgents() {
  return (
    <Link
      href="/agents"
      aria-label="Back to agents"
      className="mt-0.5 flex size-9 shrink-0 items-center justify-center rounded-button text-text transition-colors duration-150 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
    >
      <ArrowLeft className="size-5" aria-hidden="true" />
    </Link>
  );
}

function AgentTitle({ name, chip, description }: { name: string; chip: ReactNode; description: string }) {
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

/**
 * The header of an agent Zerolag built from a real project. No prototype actions: testing
 * and deploying arrive in the next update, so the one action is back to its conversation.
 */
export function ProjectAgentHeader({ agent, project }: { agent: Agent; project: ProjectAgent }) {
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
        <Button variant="secondary" asChild>
          <Link href={`/agents/new/${agent.id}`}>
            <MessageSquare aria-hidden="true" /> Open conversation
          </Link>
        </Button>
      </div>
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
              <DropdownMenuItem onSelect={() => toast("Duplicate is a prototype action. Nothing was copied.")}>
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
            <Link href={`${base}/test`}>
              <FlaskConical aria-hidden="true" /> Test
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
              {agent.name} and its test history would be removed. This prototype keeps your data, so nothing is deleted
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
                toast("Delete is a prototype action. Nothing was removed.");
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
