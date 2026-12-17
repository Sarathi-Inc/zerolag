import { Bot, ExternalLink, Users, type LucideIcon } from "lucide-react";

/** New agent (`/agents/new`): the one place to create. Its words live here for the page and its tests. */

export const NEW_AGENT_LEDE =
  "Describe work that repeats. Zerolag asks a few questions, shows you the plan, then builds it and tests it. Nothing goes live until you approve.";

export const KINDS: { icon: LucideIcon; title: string; body: string }[] = [
  {
    icon: Bot,
    title: "An AI employee",
    body: "Works inside Zerolag with your apps, on a schedule or when mail arrives. Asks before it acts, and learns from your corrections.",
  },
  {
    icon: Users,
    title: "A team",
    body: "A lead AI employee that hands parts of the work to others, reusing your agents and building the rest.",
  },
  {
    icon: ExternalLink,
    title: "A deployed agent",
    body: "Runs on its own, without Zerolag, as an API, an MCP server or an A2A agent that other systems call.",
  },
];

export const NEW_AGENT_PLACEHOLDER =
  "Describe the work. For example: every Friday, send me the support tickets that are still open";

/** "New team": New agent with "Set up a team: " in its box (kept as typed, not trimmed). */
export const newTeamHref = () => `/agents/new?prompt=${encodeURIComponent("Set up a team: ")}`;

/** Where ⌘K's "Make it a job" goes: New agent with the words in its box, not started yet. */
export const newAgentHref = (prompt?: string) =>
  prompt?.trim() ? `/agents/new?prompt=${encodeURIComponent(prompt.trim())}` : "/agents/new";
