import type { Build } from "@/lib/data";

export const FIX_ROUNDS = 3;

/** The building card's line: the first try, or a fix round worded by what failed. */
export function buildingText(build: Build): string {
  const round = build.round ?? 0;
  if (round <= 0) return "I'll show each step as it happens. You can leave — the build keeps going.";
  const casesFailed = !build.checks?.length && build.cases.some((c) => !c.passed && !c.needs_documents);
  const what = casesFailed ? "Some test cases didn't pass" : "Some checks didn't pass";
  return `${what}, so I'm fixing them (fix ${round} of ${FIX_ROUNDS}).`;
}

/** The agent was built on an older template than the latest (and no build is running). */
export function needsTemplateRebuild(build: Build | null): boolean {
  if (!build || build.status === "building") return false;
  const { templateVersion: had, latestTemplateVersion: latest } = build;
  return !!had && !!latest && had !== latest;
}
