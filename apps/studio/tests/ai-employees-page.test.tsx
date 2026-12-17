import { describe, expect, it, vi } from "vitest";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) =>
    createElement("a", { href, ...rest }, children),
}));

import { DeployedRosterRow, EmployeeRosterRow } from "@/components/studio/agent-row";
import { EmployeesHeader } from "@/components/studio/employees-header";
import type { ProjectSummary } from "@/lib/data";
import type { EmployeeSummary } from "@/lib/employees";
import { buildRoster } from "@/lib/roster";

const html = (el: Parameters<typeof renderToStaticMarkup>[0]) => renderToStaticMarkup(el);

const project = (id: string, over: Partial<ProjectSummary> = {}): ProjectSummary => ({
  id,
  title: `Agent ${id}`,
  status: "ready",
  updatedAt: "2026-12-10T10:00:00Z",
  messageCount: 2,
  ...over,
});

const employee = (agentId: string, over: Partial<EmployeeSummary> = {}): EmployeeSummary => ({
  id: `emp_${agentId}`,
  agent_id: agentId,
  name: `Helper ${agentId}`,
  status: "active",
  chat_thread_id: null,
  busy: false,
  ...over,
});

// lead leads writer (an AI employee) and copy (a deployed agent); solo can ask one other.
const projects = [project("lead"), project("writer"), project("solo"), project("copy", { title: "Copywriter" })];
const employees = [
  employee("lead", {
    name: "Announcement Lead",
    team: {
      members: [
        { project_id: "writer", name: "Writer", kind: "employee", ready: true },
        { project_id: "copy", name: "Copywriter", kind: "agent", ready: false },
      ],
    },
  }),
  employee("writer", { name: "Writer" }),
  employee("solo", { name: "Solo", can_ask_count: 1 }),
];
const roster = buildRoster(projects, employees);
const row = (id: string) => roster.employees.find((r) => r.project.id === id)!;

describe("the AI employees page", () => {
  it("leads with AI employees and offers a team", () => {
    const out = html(createElement(EmployeesHeader));
    expect(out).toContain(">AI employees</h1>");
    expect(out).toContain("They work for you inside Zerolag — alone, or as a team that hands work to each other.");
    expect(out).toContain('href="/agents/new"');
    expect(out).toContain("New AI employee");
    expect(out).toContain(`href="/agents/new?prompt=${encodeURIComponent("Set up a team: ")}"`);
    expect(out).toContain("New team");
  });

  it("shows a lead with its tag and its members nested under it, each a link", () => {
    const out = html(createElement(EmployeeRosterRow, { row: row("lead") }));
    expect(out).toContain("Team · 2");
    expect(out).toContain("Writer · AI employee · active");
    expect(out).toContain("Copywriter · agent · not deployed");
    expect(out).toContain('href="/agents/writer"');
    expect(out).toContain('href="/agents/copy"');
  });

  it("shows no tag while a new team's members are still being built", () => {
    const [building] = buildRoster([project("new")], [employee("new", { team: { members: [] } })]).employees;
    expect(html(createElement(EmployeeRosterRow, { row: building }))).not.toContain("Team ·");
  });

  it("says who a member works for, and who a solo employee can ask", () => {
    expect(html(createElement(EmployeeRosterRow, { row: row("writer") }))).toContain("Member of Announcement Lead");
    const solo = html(createElement(EmployeeRosterRow, { row: row("solo") }));
    expect(solo).toContain("Can ask 1 other");
    expect(solo).not.toContain("Team ·");
  });

  it("shows how many teams a deployed agent is on", () => {
    const copy = roster.deployed.find((p) => p.id === "copy")!;
    expect(html(createElement(DeployedRosterRow, { project: copy, teams: 1 }))).toContain("member of 1 team");
    expect(html(createElement(DeployedRosterRow, { project: copy, teams: 0 }))).not.toContain("member of");
  });
});
