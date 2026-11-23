// The permission review in plain words (ADR 0013 §2, §7; #168): what a draft would be
// allowed to do, said so someone who doesn't read specs can confirm it.

export interface GrantedAction {
  action: string; // connector_id.action
  connector: string;
  description: string | null;
  writes: boolean | null;
  approved_by: string[];
}

export interface Grants {
  actions: GrantedAction[];
  emits?: { step: string; destination: string }[];
  approval_steps?: { step: string; approver_roles: string[] }[];
  side_effects: boolean;
  knowledge: string;
  memory: string;
}

export interface Sentence {
  what: string;
  detail: string;
  risk: "reads" | "writes" | "unknown";
}

export function explain(grants: Grants): Sentence[] {
  const sentences: Sentence[] = grants.actions.map((a) => {
    const what = `${a.connector}: ${a.description ?? a.action}`;
    if (a.writes === null) {
      return { what, detail: `${a.action} isn't in this deployment's catalog.`, risk: "unknown" };
    }
    if (!a.writes) return { what, detail: "Reads only; changes nothing.", risk: "reads" };
    const who = a.approved_by.length
      ? `Each time, someone with the ${list(a.approved_by)} role must approve it first.`
      : "It does this without asking anyone first.";
    return { what, detail: `Changes things outside the agent. ${who}`, risk: "writes" };
  });
  for (const e of grants.emits ?? []) {
    sentences.push({
      what: `Send a ${e.destination} event`,
      detail: `Sends data out of the platform, at the ${e.step} step.`,
      risk: "writes",
    });
  }
  for (const a of grants.approval_steps ?? []) {
    sentences.push({
      what: `A person approves at ${a.step}`,
      detail: a.approver_roles.length
        ? `Someone with the ${list(a.approver_roles)} role sees the exact action and approves or rejects it.`
        : "No approver role is named: nobody could approve it.",
      risk: a.approver_roles.length ? "reads" : "unknown",
    });
  }
  if (grants.knowledge === "read") {
    sentences.push({
      what: "Search the knowledge base",
      detail: "Only documents the person running it may read.",
      risk: "reads",
    });
  }
  if (grants.memory === "read" || grants.memory === "read_write") {
    sentences.push({
      what: grants.memory === "read" ? "Read what it remembers" : "Read and write what it remembers",
      detail: "Only about the person running it, in the categories its spec names.",
      risk: grants.memory === "read" ? "reads" : "writes",
    });
  }
  return sentences;
}

function list(roles: string[]): string {
  return roles.length === 1 ? roles[0] : `${roles.slice(0, -1).join(", ")} or ${roles.at(-1)}`;
}
