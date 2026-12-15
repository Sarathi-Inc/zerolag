/** A change to a built chat, io or task agent, as the draft payload reports it
 *  (services/zerolag/zerolag/builder/change.py `change_view`). */
export type DraftChange = {
  phase: "waiting" | "building" | "failed" | "checking" | "stable" | "unstable";
  version: number | null;
  warnings: string[];
  error: string | null;
  checked: boolean;
  deployed: boolean;
};

export const BUILT_CHANGE_PLACEHOLDER = "Describe a change to this agent";

/** The chat is open on a built agent, unless a change is being built or checked. */
export function canChat(d: { status: string; change: DraftChange | null; hasReadyBuild: boolean }): boolean {
  if (!d.hasReadyBuild) return false;
  if (d.status !== "ready" && d.status !== "build_failed") return false;
  return d.change?.phase !== "building" && d.change?.phase !== "checking";
}

const WARNINGS: Record<string, string> = {
  core: "A core test that passed before now fails.",
  regression: "Tests that passed before now fail.",
  quality: "Answers scored lower than before.",
  cost_time: "It costs or takes over 20% more than before.",
};

export function warningSentence(rule: string): string {
  return WARNINGS[rule] ?? "A saved test changed.";
}

export type ChangeCard = {
  tone: "progress" | "ok" | "problem";
  text: string;
  lines: string[];
  action: "redeploy" | "deploy" | "fix" | null;
};

/** Shown instead of Deploy/Redeploy to a collaborator: deploying is owner-only. */
export const OWNER_DEPLOYS = "The agent's owner can deploy it.";

/** What the result card under the chat says about a change; null when the review card covers it.
 *  `canDeploy`: false for a collaborator (deploy is owner-only), so no Deploy/Redeploy is offered. */
export function changeCard(c: DraftChange | null, canDeploy = true): ChangeCard | null {
  if (!c || c.phase === "waiting") return null;
  switch (c.phase) {
    case "building":
      return { tone: "progress", text: "Building the change…", lines: [], action: null };
    case "checking":
      return { tone: "progress", text: "Checking the change against your saved tests…", lines: [], action: null };
    case "stable":
      return {
        tone: "ok",
        text: c.checked ? "This change passed its checks." : "The change built, but your saved tests weren't checked.",
        lines: canDeploy ? [] : [OWNER_DEPLOYS],
        action: canDeploy ? (c.deployed ? "redeploy" : "deploy") : null,
      };
    case "unstable":
      return {
        tone: "problem",
        text: "This change needs another look.",
        lines: c.warnings.map(warningSentence),
        action: "fix",
      };
    case "failed":
      return {
        tone: "problem",
        text: "This change needs another look.",
        lines: [c.error ?? "The change could not be built."],
        action: "fix",
      };
  }
}

/** How a deploy that stopped running ended: the previous version still serves, or nothing does. */
export type DeployEnd = { live: "previous" | "none"; error: string | null };

/** How the deploy ended, from the deployment the server reports once it's no longer
 *  `deploying`; null when it finished. The server clears `error` when a deploy starts, so an
 *  error read after the deploy was accepted is this deploy's. */
export function deployEnd(dep: { status: string; error: string | null }): DeployEnd | null {
  if (dep.status === "failed") return { live: "none", error: dep.error };
  if (!dep.error) return null;
  return { live: dep.status === "running" ? "previous" : "none", error: dep.error };
}

/** The card while a deploy of the change runs, or after it ended without finishing. */
export function deployCard(state: "deploying" | DeployEnd, wasDeployed: boolean): ChangeCard {
  if (state === "deploying") {
    return { tone: "progress", text: wasDeployed ? "Redeploying…" : "Deploying…", lines: [], action: null };
  }
  const text = !wasDeployed
    ? "The deploy didn't finish."
    : state.live === "previous"
      ? "The redeploy didn't finish. The previous version is still live."
      : "The redeploy didn't finish, and the agent isn't running now.";
  return {
    tone: "problem",
    text,
    lines: state.error ? [state.error] : [],
    action: wasDeployed ? "redeploy" : "deploy",
  };
}
