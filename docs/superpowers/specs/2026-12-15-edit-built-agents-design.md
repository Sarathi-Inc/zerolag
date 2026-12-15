# Edit built agents through the builder chat

Approach A chosen by the owner 2026-12-15. A project (builder, build, Studio chat).

## Why

An invited user (two built io agents) couldn't change either agent: once a chat, io or task
agent's plan is approved, the builder refuses messages and the Studio greys out the box with
"This plan is approved.", with no way forward. AI employees can already be changed after
approval. The owner wants every agent to keep improving through the same chat: "AI employees or
agents can be edited".

## What the owner decided

- Built chat, io and task agents accept change requests in their builder chat after approval,
  like AI employees.
- The deployed agent keeps serving its current version while a change is discussed, approved and
  built.
- When the new version **looks stable**, the chat prompts **Redeploy**. Only when the owner
  clicks it does the new code go live.
- Approach A: the change is a draft beside the live agent, reusing versions, the saved-test
  comparison, revert and deploy (not the Level 8 improve path, not a copy per change).
- A change that builds successfully becomes the agent's **current version** at once (as builds
  do today): Preview/Test, saved tests and the improver move to it so the owner can try it; the
  deployed agent stays on the old version until Redeploy; Revert brings the old one back.

## Goals, non-goals, anti-goals

- **Goals:** change a built agent by chatting; the live agent untouched until Redeploy; a clear
  "stable / not stable" result in the chat; one-click revert keeps working across the change.
- **Non-goals:** AI employees (their path stays as is); switching an agent's type (chat ↔ io ↔
  task) — that's a new agent; automatic redeploy; removing knowledge bases a change drops (they
  stay connected, as today); new checks for task agents beyond their build test cases.
- **Anti-goals:** a waiting draft or a failed change build that stops Preview, Deploy, Rebuild
  or Revert of the agent's current version (while a change *builds*, Rebuild and Revert say
  "busy" for those minutes, as for any build today — see 5); a new plan going live without the owner's click
  (including through a Level 8 automatic release); saved tests or the improver reading an
  unapproved draft.

## How it works today (relevant parts)

- `builder/loop.py:97` refuses a turn unless status is `conversing`/`prd`, or `ready` for an
  employee. `builder/tools.py` `submit_prd` adds a `PrdVersion` and sets `project.status = "prd"`.
- Approve (`builder/routes.py:275-306`) refuses `approved/ready/build_failed` except employees;
  for agents it starts `generate/build.py` `start_build`, which sets status `building`.
- `_finish` (`build.py:546-618`): on success `versions.store.add_version(kind="plan")` (new
  AgentVersion, clears the revert pin, copies build cases to saved cases), marks the
  `rebuild_check` pending for chat/io with saved tests, closes stale proposals; status becomes
  `ready` or `build_failed`.
- Deploy (`runtime/deploy.py:682`) and Preview require `status == "ready"` and use the current
  build; a running deployment keeps serving `deployed_build_id` until redeployed.
- `versions/rebuild_check.py`: saved tests on the replaced and the new version, warnings only
  (core broken, regressions, quality, >20% cost/time).
- `versions/cases.py:64` `plan_data` reads the **latest** PrdVersion — also an unapproved draft.
- Studio: `apps/studio/app/(studio)/agents/new/[draftId]/page.tsx` disables the input when
  approved and not an active employee (`:413`), shows Approve while status is `prd` (`:426`).

## Design

1. **Builder turns on built agents.** A turn is allowed when the project is a built agent
   (status `ready` or `build_failed` with at least one successful build) or an employee, as well
   as `conversing`/`prd`. Turns are still refused while a build of this agent runs ("Zerolag is
   already building this agent.") and while an improvement is being tested (existing sentence).
2. **A change is a draft that doesn't touch the project status.** On a built agent `submit_prd`
   adds the next `PrdVersion` unapproved and leaves `project.status` as it is. "There is a
   change waiting" = the latest PrdVersion is unapproved and an earlier one is approved. A newer
   draft replaces the waiting one (the old draft stays in history, never built).
3. **The type stays.** A change to a built agent keeps its template (like `STAYS_EMPLOYEE`);
   the builder is told so and `submit_prd` refuses a template switch with a plain sentence
   ("To change what kind of agent this is, start a new agent.").
4. **Readers use the approved plan.** `plan_data` and every reader listed in "How it works
   today" (saved-case validation, `copy_build_cases`, `_checkable`, pools, the judge,
   `default_autonomy`), plus `builder/routes.py` `_retitle`, read the latest **approved**
   PrdVersion; only the builder and the review
   card read the draft. A project with no approved plan yet behaves as today.
5. **Approving a change builds it beside the live version.** Approve on a built agent approves
   the draft and starts the build without setting the project status to `building` (the Build
   row carries `building`). While it builds, Preview and Deploy keep working on the current
   version; Rebuild, Revert and improvements are refused as "busy" by the existing one-build-per-
   agent lock (`generate/build.py` `build_running`) — *my call*: a few minutes of "busy" instead
   of reworking build locking and version ordering. On success `_finish` adds the version as today (it becomes the current
   build for Preview and Deploy, the deployed container keeps the old one) and the project stays
   `ready`. On failure the project stays as it was and the current version is unchanged.
5a. **Rebuild uses the current version's plan** (*my call*). `/rebuild` and `/rebuild-template`
   rebuild the plan of the agent's current version (its build's `prd_version`), not the latest
   PrdVersion: a waiting draft never blocks them, and a failed or reverted change can never go
   out through a Rebuild.
6. **Stable or not.** After a change build: stable = the build succeeded (its own test cases
   passed) **and**, for chat and io agents with saved tests, the rebuild check finished with no
   warnings. Task agents and agents without saved tests: the build alone. The chat waits for the
   check (showing "Checking the change against your saved tests…"). If the check is switched off
   (`rebuild_check_on_build`) or fails to run, the card says the build passed but the saved
   tests weren't checked, and still offers Redeploy (*my call*).
7. **The chat prompts Redeploy.** A result card in the builder chat:
   - stable and the agent is deployed → "This change passed its checks." + **Redeploy** (calls
     the existing deploy route, which swaps the container; the old one serves until the new one
     is up).
   - stable and never deployed → **Deploy**.
   - not stable → the build error or the check's warnings in plain sentences + "Tell me what to
     fix" (focuses the input). No Redeploy button; the Deploy tab still works (the check never
     blocks a deploy, as today).
   Revert (existing) brings back the previous version after a redeploy.
8. **No surprise go-live.** While the agent's deployment is **running** a build older than its
   newest successful plan change, Level 8 doesn't start improvements or release automatically
   for it (*my call*: agents never deployed, or stopped, aren't held); it
   resumes after the owner deploys or reverts. Existing waiting proposals are closed on the new
   version as today.
9. **Title and address.** A change's approval doesn't retitle a built agent (the deployed slug
   is fixed at first deploy, so the name would drift from the address): `_retitle` is skipped
   when the project already has a successful build.
10. **Builder prompt.** One short section: a built agent can be changed; each change request
    gets a new plan with the same template and the same tools unless asked; the owner approves,
    Zerolag builds and checks it, and the owner redeploys from the chat. The decline rules still
    apply to every change.
11. **Studio.** The input stays enabled for built agents, with the placeholder "Describe a change
    to this agent". The review card (Approve) shows for a waiting draft; build progress and the
    result card (7) show in the chat for a change build. The "This plan is approved." lock stays
    only for an agent that has never finished a build.

## Constraints

- No new dependencies. Errors shown to people are plain sentences. A request's writes are
  committed before its response. Migrations only if a column is needed (the design aims for
  none: draft-ness comes from `approved_at`, the change build from the Build row).
- Builder prompt changes need the builder evals (about $1), compared with BASELINE.md; add
  eval cases for a change request on a built chat agent and a refused type switch.
- `scripts/check` passes; Studio flows covered by the Studio tests (they don't start on the
  owner's machine today — fix or record that before merge).

## Left to the builder

- Where "built agent" and "change waiting" live as helpers (one place, used by loop, tools,
  routes, Studio API payload).
- How the Studio learns about the change build and check (existing project payload fields vs a
  small addition).
- Exact wording of the result card beyond the sentences above.
