import type { Agent } from "../data/types";
import { ago } from "./time";

export const SAMPLE_AGENTS: Agent[] = [
  {
    id: "customer-support-agent",
    name: "Customer Support Agent",
    description: "Answers questions, checks orders, and escalates issues.",
    status: "active",
    template: "chat",
    model: "Claude Sonnet",
    updatedAt: ago(125),
  },
  {
    id: "research-assistant",
    name: "Research Assistant",
    description: "Finds, analyzes and summarizes information.",
    status: "draft",
    template: "chat",
    model: "Claude Sonnet",
    updatedAt: ago(60 * 26),
  },
  {
    id: "lead-qualifier",
    name: "Lead Qualifier",
    description: "Scores inbound leads and passes the good ones to sales.",
    status: "needs_attention",
    template: "io",
    model: "Claude Haiku",
    updatedAt: ago(60 * 5),
  },
  {
    id: "daily-report-bot",
    name: "Daily Report Bot",
    description: "Runs the daily analysis and sends the summary to your team.",
    status: "paused",
    template: "io",
    model: "Claude Haiku",
    updatedAt: ago(60 * 24 * 3),
  },
  {
    // Review fixture for long names: last, so Home's recent list (first 4) never shows it.
    id: "long-name-fixture",
    name:
      "Long Name Fixture: an agent whose name keeps going on well past any sensible width, so the header and tabs have to cope.",
    description: "A fixture for checking how very long names are shown.",
    status: "draft",
    template: "chat",
    model: "Claude Haiku",
    updatedAt: ago(60 * 24 * 7),
  },
];
