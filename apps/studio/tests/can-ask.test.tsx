import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("sonner", () => ({ toast: () => {} }));
vi.mock("@/lib/data/handoffs", () => ({
  getCanAsk: vi.fn(),
  setCanAsk: vi.fn(),
  getCanAskOptions: vi.fn(),
}));

import {
  CAN_ASK_EMPTY,
  CAN_ASK_LEAD_NOTE,
  CAN_ASK_MAX,
  afterSave,
  canAskView,
  loadCanAsk,
  pickable,
  saveCanAsk,
  type CanAskViewState,
} from "@/components/studio/employee/can-ask";
import { ApiError } from "@/lib/api";
import { getCanAsk, getCanAskOptions, setCanAsk, type CanAskMember } from "@/lib/data/handoffs";

const m = (id: string, over: Partial<CanAskMember> = {}): CanAskMember => ({
  project_id: id,
  name: `Agent ${id}`,
  kind: "agent",
  job: `Does ${id}`,
  ready: true,
  ...over,
});
const research = m("r", { name: "Research agent", job: "Finds sources" });
const writer = m("w", { name: "Writer", kind: "employee", job: "Writes drafts", ready: false });
const idle = m("i", { name: "Idle agent", ready: false });

const state = (over: Partial<CanAskViewState> = {}): CanAskViewState => ({
  members: [research, writer],
  selection: [research, writer],
  options: [research, writer, idle],
  picking: false,
  busy: false,
  error: null,
  isLead: false,
  canEdit: true,
  ...over,
});
const html = (s: CanAskViewState) => renderToStaticMarkup(canAskView(s));
const esc = (t: string) => t.replace(/'/g, "&#x27;");

beforeEach(() => vi.clearAllMocks());

describe("Can ask", () => {
  it("lists each member with its kind, its job and a not-ready tag", () => {
    const out = html(state({ selection: [research, writer, idle], members: [research, writer, idle] }));
    expect(out).toContain("Research agent");
    expect(out).toContain("Finds sources");
    expect(out).toContain("Writer");
    expect(out).toContain("AI employee");
    expect(out).toContain("Writes drafts");
    // an employee that isn't active is paused; an agent that isn't deployed is not deployed
    expect(out).toContain("Paused");
    expect(out).toContain("Not deployed");
    expect(out).toContain('aria-label="Remove Writer"');
  });

  it("says so when it hands work to nobody", () => {
    expect(html(state({ members: [], selection: [] }))).toContain(esc(CAN_ASK_EMPTY));
    expect(CAN_ASK_EMPTY).toBe("It doesn't hand work to other agents.");
  });

  it("shows the lead note only for a team lead", () => {
    expect(CAN_ASK_LEAD_NOTE).toBe("This list comes from its team plan; approving a new team plan replaces it.");
    expect(html(state({ isLead: true }))).toContain(CAN_ASK_LEAD_NOTE);
    expect(html(state())).not.toContain(CAN_ASK_LEAD_NOTE);
  });

  it("disables Add at the most it can ask", () => {
    const eight = Array.from({ length: CAN_ASK_MAX }, (_, i) => m(`a${i}`));
    const full = html(state({ members: eight, selection: eight }));
    expect(full).toMatch(/<button[^>]*disabled=""[^>]*>[^<]*(<svg[\s\S]*?<\/svg>)?\s*Add/);
    const room = html(state());
    expect(room).not.toMatch(/<button[^>]*disabled=""[^>]*>[^<]*(<svg[\s\S]*?<\/svg>)?\s*Add/);
  });

  it("offers only agents that aren't listed yet", () => {
    expect(pickable([research, writer, idle], [research])).toEqual([writer, idle]);
    const out = html(state({ picking: true }));
    expect(out).toContain("Idle agent");
    expect(out).toContain('aria-label="Add Idle agent"');
    expect(out).not.toContain('aria-label="Add Writer"');
  });

  it("keeps the unsaved selection and shows the server's sentence when the list is refused", async () => {
    vi.mocked(setCanAsk).mockRejectedValueOnce(new ApiError(400, "An AI employee can ask at most 8 agents."));
    const outcome = await saveCanAsk("prj_1", [research, writer, idle]);
    expect(setCanAsk).toHaveBeenCalledWith("prj_1", ["r", "w", "i"]);
    const before = state({ selection: [research, writer, idle], busy: true });
    const after = afterSave(before, outcome);
    expect(after.error).toBe("An AI employee can ask at most 8 agents.");
    expect(after.selection).toEqual([research, writer, idle]);
    expect(after.members).toEqual([research, writer]);
    expect(after.busy).toBe(false);
    const out = html(after);
    expect(out).toContain("An AI employee can ask at most 8 agents.");
    expect(out).toContain("Idle agent");
    expect(out).toContain("Save");
  });

  it("takes the saved list as the server returns it", async () => {
    vi.mocked(setCanAsk).mockResolvedValueOnce([research]);
    const after = afterSave(state({ selection: [research], error: "old" }), await saveCanAsk("prj_1", [research]));
    expect(after).toMatchObject({ members: [research], selection: [research], error: null });
    expect(html(after)).not.toContain(">Save<");
  });

  it("shows a collaborator the list read-only and asks for no options", async () => {
    const got = await loadCanAsk("prj_1", false, [research]);
    expect(got).toEqual({ members: [research], options: null });
    expect(getCanAsk).not.toHaveBeenCalled();
    expect(getCanAskOptions).not.toHaveBeenCalled();
    const out = html(state({ canEdit: false, options: null }));
    expect(out).toContain("Research agent");
    expect(out).not.toContain("Remove");
    expect(out).not.toContain("Add");
    expect(out).not.toContain("Save");
  });

  it("loads the list and the options for the owner", async () => {
    vi.mocked(getCanAsk).mockResolvedValueOnce([research]);
    vi.mocked(getCanAskOptions).mockResolvedValueOnce([research, writer]);
    expect(await loadCanAsk("prj_1", true, [])).toEqual({ members: [research], options: [research, writer] });
  });
});
