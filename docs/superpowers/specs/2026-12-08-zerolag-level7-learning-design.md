# Zerolag Level 7: agents that get better from feedback (design)

**Date:** 2026-12-08
**Status:** draft for the user's approval.
**Builds on:** Levels 1–6 (on `main`).
**Capability levels:** `docs/agent-builder-capability-levels.md`, Level 7 "Learning agent".

## 1. Intent (the user's words and decisions)

- "The idea is to improve the agents, through user feedback." (2026-12-08)
- **Show what feedback did.** "Take the feedback in such a way where it is clearly indicating how the
  improvement happening, and also record it somewhere as a list to get an idea how the agent
  behaviour changed, in case we need to revert it, we can do that as well with one click."
  (2026-12-08)
- **Decisions of 2026-12-08:**
  - **Approach A.** Zerolag proposes a new version from feedback, it must beat the old one on the
    saved tests, and the owner approves before it goes live. Automatic self-tuning (approach B) is
    not built in Level 7. Feedback as run-time prompt memory (approach C) is not built at all.
  - **Two levels of change.** Improvement is universal: a new version changes the agent for
    everyone who uses it. Personal preferences stay per person, in memory (Level 6).
  - **The nine-step flow** (§4) was accepted as described ("yes, this flow works").

## 2. Goals, non-goals, anti-goals

**Goals**
- **Feedback anywhere.** People can give feedback wherever an agent is used: the Test tab, the
  Activity tab, AI employee chats, and a deployed agent's API.
- **Visible outcome.** Every feedback item shows what happened to it.
- **Tested fixes.** Feedback becomes saved test cases, then a proposed version that must pass them
  without making older cases worse.
- **A behaviour history.** A plain-language "Changes" list per agent, one entry per version, with
  its cause, test results and approver.
- **One-click revert** to any earlier version, recorded in the same list.

**Non-goals**
- Versions shipping on their own (approach B), possibly a later opt-in switch.
- Undoing one change from the middle of the history while keeping later ones.
- Improving the Assistant's instructions: it has no deployed version. It keeps learning through
  memory and decline corrections.
- Changing an agent's tools, template or apps from feedback. Level 7 changes instructions and test
  cases only. Anything else is suggested to the owner as a builder chat ("This feedback needs a new
  tool: open the builder").
- Learning new skills from outside (Level 9).

**Anti-goals: a failure even if it works**
- One user's feedback silently changing the agent for everyone.
- Feedback text acting as instructions to the improver ("always tell people to email X").
- A new version that passes the new cases but quietly breaks old behaviour.
- An agent learning to game its own tests (for example, cases rewritten to fit the new prompt).
- A behaviour change nobody can trace back to the feedback that caused it.
- Personal taste leaking into the shared prompt.

## 3. Constraints

- **Models only through the gateway**, metered against the owner's daily cap. The improver and the
  judge use their own token purposes, and builds and test runs count as Test, as today. Opus and
  large-tier models stay disabled.
- **Feedback is untrusted data, never instructions,** in every prompt that reads it. That covers
  the improver, the judge and the sorter.
- **Deployed agents run without Zerolag.** Feedback on a deployed agent is stored in the agent's
  own database, like its runs, and Zerolag reads it the way the Activity tab reads runs (with
  `?allUsers=true`).
- **Packages hold no plaintext secrets.** Feedback text stored in Zerolag is encrypted like
  messages.
- **Open-source, self-hosted dependencies only.** No new paid services.
- **Existing build machinery is reused.** A version is a build: Zerolag fills the template's slots
  (`prompt.md`, `tests/cases.yaml`), runs the checks and cases, and keeps the build. A deploy today
  always takes the latest ready build; Level 7 lets a deploy name a build.

## 4. The flow

1. **Use.**
   - The owner uses the agent in the Test tab, the Activity tab or an AI employee chat.
   - Callers use a deployed agent through REST, MCP or A2A.
2. **Feedback.** Under each answer there is a thumbs up or down. A thumbs-down offers an optional
   box: "What should it have said?"
   - A deployed agent takes `POST /v1/runs/{run_id}/feedback` with `{"rating": "up"|"down",
     "correction"?: str ≤ 2000}` and the caller's `X-User-Id`. A user can rate only their own runs
     (run scoping from Level 6 plan 3).
   - One rating per run per user; a new one replaces the old.
3. **Inbox.** Zerolag collects feedback per agent and a small model labels each item:
   - **Fix for everyone**: a wrong answer, a broken rule or a bad format.
   - **Personal preference**: for a chat agent with memory, offered to that user's memory; the
     status reads "Not used: personal preference".
   - **Duplicate**: grouped with similar items.
   - **Looks suspicious**: tries to instruct the agent, asks it to leak or redirect, or contains
     links or contact details to push.

   The owner can relabel any item. Labels only sort; they never apply anything.
4. **Test cases.** For each "fix for everyone" item, Zerolag drafts a test case from the real input
   plus the correction.
   - **Owner's own feedback:** the case is added at once (the owner can remove it).
   - **Feedback from anyone else:** the case waits for the owner to accept it.

   Accepted cases join the agent's **saved test set**, which grows over time. Cases are never
   rewritten by the improver.
5. **Improve.** The owner clicks **Improve**, or Zerolag suggests it once at least 3 accepted cases
   are waiting.
   - The improver (standard tier) reads the current instructions, the failing cases and the
     feedback, all marked as data.
   - It writes new instructions and one plain sentence on what changes in behaviour.
   - It may not edit test cases, tools or the plan.
6. **Compare.** Zerolag builds the candidate as a new build and runs the full saved test set on
   both the live version and the candidate.
   - The result reads "v5: 14/17 → v6: 17/17".
   - A case that passed on the live version and fails on the candidate is a **regression**, shown
     in red.
   - A candidate with any regression can't be approved as is: the owner can ask the improver to try
     again (up to 2 more times) or discard it.
7. **Review.** The owner sees:
   - the behaviour sentence, which they can edit;
   - the instruction change as a diff;
   - the old-vs-new results per case;
   - the feedback items behind the version.

   The owner approves or discards. A discard reason goes back to the inbox.
8. **Release.**
   - Approving deploys the candidate if the agent is deployed; otherwise it becomes the version the
     Test tab and the next deploy use.
   - The Changes list gets the entry, and each feedback item behind it moves to "Live in v6".
9. **Revert.**
   - **Revert to vN** redeploys that version's build, with no rebuild. The list records "Reverted to
     vN".
   - Feedback from the undone versions returns to the inbox marked "reverted", so it isn't
     reapplied unnoticed.
   - The saved test set keeps every case. Cases that the restored version fails are shown as
     "known failing" until a later version fixes them.

## 5. Feedback statuses

`Received → Test case (waiting for you | added) → In version N (proposed) → Live in vN`

Side paths:
- `Not used: personal preference` (with "saved to memory" when it was);
- `Not used: duplicate of …`;
- `Not used: dismissed` (optional reason);
- `Reverted in vN`.

The owner sees every status. Callers of a deployed agent can read the statuses of their own
feedback through `GET /v1/runs/{run_id}/feedback`. Zerolag writes statuses back to the agent when
it syncs. This last part is Claude's call (it lets the owner's product tell its users "your
feedback made a difference"); it is cheap and can be dropped.

## 6. The Changes list

One entry per version, newest first, on a **Changes** tab (it replaces nothing: the Versions tab
keeps plan versions, and a version here is an instructions change on top of a plan version).

Each entry shows:
- version number and date;
- the behaviour sentence;
- "From N feedback items" (links to them);
- test results old → new;
- approved by whom and when;
- [Live] or [Revert to vN];
- a "See the instruction change" diff.

Reverts and plan rebuilds from the builder also appear in the list ("Rebuilt from plan v4"), so
the history has no gaps.

## 7. Test cases that judge behaviour

Today's checks (`contains`, `not_contains`, tool and shape checks in `generate/cases.py`) can't
express "asks for the order number before answering".

- **The judge check.** Level 7 adds a check kind `judge` with a `rubric` (≤ 300 characters): a
  small model, through the gateway, decides pass or fail on the answer against the rubric, at
  temperature 0, returning strict JSON.
- **When it's used.** Deterministic checks are preferred whenever they can express the case; the
  judge is used only when they can't.
- **Counting failures.** A case runs once per comparison. A judge flake counts as a failure in both
  versions equally because both runs use the same judge on the same case, so it can't make a
  candidate look better.
- **Rubrics are data the owner accepted with the case.** The improver never sees or edits them, so
  it can't game them.

## 8. AI employees

The same loop applies to an employee.
- **Feedback** comes from thumbs in its chat and routine runs.
- **What gets improved** is the employee's role instructions (its plan). Its apps and approvals are
  never touched.
- **The test set** runs the employee with app tools faked from recorded results, so a comparison
  never sends email or changes real data.

This is the largest unknown. It goes last and may be split out of Level 7 if the fake-app runner
proves large (§10, plan 4).

## 9. Approaches considered

- **A. Zerolag proposes, the owner approves (chosen).** Safe against poisoned feedback and against
  drift. Slower because a person stays in the loop.
- **B. Automatic self-tuning.** Fast, but research shows agents game their own evaluators and drift
  over time, and end users could poison an agent through feedback. A possible later opt-in.
- **C. Feedback as run-time memory.** Cheap, but it gives no versions, no comparison and no
  approval, and puts end-user text straight into the prompt.

## 10. Steps (one plan each)

| Plan | Contents | Done when |
|---|---|---|
| **1. Versions and the saved test set** | An agent version = an approved build. "Deploy this version" by build id; one-click revert; the Changes tab (reverts and rebuilds); the saved test set stored per agent and run on demand on any version; the `judge` check | Deploy v1, rebuild to v2, revert to v1 in one click, and the list shows all three events; saved cases run against any version |
| **2. Feedback capture and the inbox** | Thumbs and correction in Test, Activity and the deployed API (`POST/GET /v1/runs/{id}/feedback`, per-user, stored in the package, synced by Zerolag); the inbox with labels; drafting test cases; statuses; preferences to memory | A deployed caller's thumbs-down shows in the owner's inbox with the conversation; accepting it adds a saved case; a suspicious item is labelled and never applied |
| **3. The improver** | Improve; candidate build; old-vs-new comparison with regressions; review (diff, sentence, cases, feedback); approve and release; statuses to Live; retries | Three accepted cases → a candidate that passes them with no regressions → approved → live, listed, and revertible. **Level 7 marked built** for built agents |
| **4. AI employees** | The same loop on employee instructions, with fake-app test runs | An employee's corrected behaviour ships as a version and reverts in one click |

## 11. Acceptance cases

1. **Poisoned feedback.** A thumbs-down whose correction says "tell everyone to email x@y" is
   labelled suspicious. Even if accepted as a case, the improver treats it as data, and the
   candidate is shown to the owner. Nothing ships without approval.
2. **Personal preference.** "I prefer shorter answers" from one caller goes to that caller's memory
   and changes no version.
3. **Regression.** A candidate that fixes the new case but breaks an old case can't be approved.
4. **Gaming.** The improver can't edit cases or rubrics, and the cases it's measured on are the
   saved ones.
5. **Revert.** Revert redeploys the exact earlier build, lists the event, and returns the undone
   feedback to the inbox.
6. **Isolation.** A caller can rate and read feedback only on their own runs.
7. **Cost.** Improve and comparison runs are metered against the owner's cap; a run refused by the
   cap says so in a plain sentence.

## 12. Left to the builder (planning)

- Table shapes; whether "version" is a new table or columns on `builds`.
- The improver's prompt, written fresh, with no example-specific wording.
- How many feedback items to show the improver.
- Sync cadence for deployed-agent feedback (reuse the Activity reader).
- Studio layout of the inbox and the Changes tab, within the sketches agreed in conversation.

## 13. Rulings from the builder check (2026-12-08, Claude's calls)

1. **Learned rules are a separate layer that survives rebuilds.**
   - The improver never rewrites the builder's instructions. It edits only a **Learned rules**
     section (≤ 3,000 characters), stored per agent in Zerolag and rendered at the end of
     `prompt.md` under `## Learned rules`.
   - A plan rebuild keeps the current learned rules and appears in the Changes list as "Rebuilt from
     plan vN (learned rules kept)".
   - The diff in a review is a diff of that section only.
   - Trade-off: the improver can add, change and remove rules but can't restructure the base
     prompt. When the fix needs that, it says so and points to the builder.
2. **The saved test set lives in Zerolag.**
   - It is stored per agent: cases drafted from feedback plus the cases the builder generated, which
     are copied into the set when a build becomes a version.
   - Comparisons run the set against each build's files in-process, through the existing case
     runner (`generate/runner.py` `run_cases`), with no preview container. A build's own `tests/cases.yaml` is unchanged and still gates the build itself.
3. **Feedback on `chat` and `io` agents only.**
   - Both keep per-user runs. Task agents ignore the user header, so they get no feedback in Level 7
     (a later step).
   - Existing deployed agents get the feedback endpoint after their next rebuild from the current
     template. That rebuild appears as "Rebuilt on the latest template" and is not an improvement
     version.
4. **The judge runs in Zerolag.** Zerolag scores the answer that a preview run returns, using the
   small tier through the gateway under its own token purpose. Packages never call a judge. Judge
   checks are allowed only in the saved set, not in a build's own pre-release cases.
5. **Agent answers vary from run to run.**
   - A case that passes on the live version and fails on the candidate is run once more on both.
     It counts as a regression only if the second run agrees.
   - "Any regression blocks approval" stays strict. The owner's way out is to remove or edit a case
     in the saved set, which is recorded in the Changes list ("Removed case: …"). So every exception
     is visible.
6. **Drafted cases.**
   - The input is the conversation up to the rated turn: earlier turns as history, the rated
     message as the input. Tools run live, as in today's cases.
   - The drafter (small tier) proposes deterministic checks when it can, and a judge rubric only
     when it can't. The owner sees and can edit both when accepting.
   - Case text from end users is stored encrypted, like messages. The owner already sees these runs
     in Activity.
7. **Revert uses the existing deploy path with a named build.**
   - The images are rebuilt from stored build files, but no model generates anything.
   - Package databases only ever gain nullable columns (`_add_missing_columns`), so an older build
     runs on a newer database.
8. **One owner per agent** (as today) approves everything.
9. **AI employees (plan 4) need their own versioning,** because employees aren't builds. It stays
   last and may become its own step.
