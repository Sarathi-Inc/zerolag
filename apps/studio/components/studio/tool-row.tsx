"use client";

import { MoreHorizontal, Plug, ShieldCheck } from "lucide-react";
import type { Tool } from "@/lib/data";
import { relativeTime } from "@/components/studio/agent-row";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

export function ToolRow({ tool, onSetConnected }: { tool: Tool; onSetConnected: (id: string, on: boolean) => void }) {
  const disconnected = tool.status === "paused";
  const degraded = tool.status === "connected" && tool.health === "degraded";
  const canReconnect = disconnected || degraded;

  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-3 p-4">
      <span className="flex size-10 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary">
        <Plug className="size-5" aria-hidden="true" />
      </span>
      <div className="min-w-0 flex-1 basis-48">
        <p className="truncate text-[15px] font-semibold text-text">{tool.name}</p>
        <p className="truncate text-[13px] text-muted">{tool.description}</p>
        <p className="mt-0.5 text-[13px] text-muted">
          {tool.lastUsedAt ? `Last used ${relativeTime(tool.lastUsedAt)}` : "Not used yet"}
          {tool.secretSet ? <span> · Credential ••••••••</span> : null}
        </p>
      </div>
      <div className="flex items-center gap-2">
        {degraded ? (
          <StatusChip status="needs_attention" />
        ) : disconnected ? (
          <StatusChip status="paused" label="Disconnected" />
        ) : (
          <StatusChip status="connected" />
        )}
        <Popover>
          <PopoverTrigger asChild>
            <Button variant="secondary" size="sm" aria-label={`Permissions for ${tool.name}`}>
              <ShieldCheck aria-hidden="true" /> Permissions
            </Button>
          </PopoverTrigger>
          <PopoverContent align="end" aria-label={`${tool.name} permissions`}>
            <p className="text-[13px] font-medium text-text">{tool.name} can</p>
            <ul className="flex flex-col gap-1">
              {tool.scopes.map((s) => (
                <li key={s} className="font-mono text-[13px] text-text">
                  {s}
                </li>
              ))}
            </ul>
          </PopoverContent>
        </Popover>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="tertiary" size="icon" aria-label={`Actions for ${tool.name}`}>
              <MoreHorizontal aria-hidden="true" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {canReconnect ? (
              <DropdownMenuItem onSelect={() => onSetConnected(tool.id, true)}>Reconnect</DropdownMenuItem>
            ) : null}
            {disconnected ? null : (
              <DropdownMenuItem onSelect={() => onSetConnected(tool.id, false)}>Disconnect</DropdownMenuItem>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </li>
  );
}
