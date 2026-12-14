# Zerolag Level 8: self-evolving agents, held to a release standard (design)

**Date:** 2026-12-13
**Status:** draft for the user's approval.
**Builds on:** Levels 1–7 (on `main`, 897c5de), above all Level 7's saved tests, judge, versions,
revert, feedback inbox and improver.
**Capability levels:** `docs/agent-builder-capability-levels.md`, Level 8 (the source of truth;
updated with this design).

## 1. Intent (the user's words and decisions)

- Target, 2026-12-11: "self-evolving reliable AI employees you can depend on". The landing promises
  agents "that prove every change on your own work before it goes live". Today the owner presses
  Improve and approves every change, so the agent drafts changes; it doesn't improve itself.
- 2026-12-13: "whenever agent evolves it needs to follow a metrics and evals to be satisfying."
- 2026-12-13: "if we mention approvals everywhere, then how will it be self improving? can we ensure
  accuracy.. and mechanism which reduces the risk?" Research was checked against the official
  GitHub code of GEPA/DSPy, ACE, the Darwin Gödel Machine, Argo Rollouts, Kayenta, Promptfoo,
  Hermes Agent and OpenClaw (§10).
- 2026-12-13 decisions:
  - **Approval moves from each change to the rules of the game.** The owner sets once what an agent
    may change and how changes are proven; automatic gates approve each change; the owner sees
    exceptions and a report afterwards with Undo.
  - **Earned autonomy** replaces "Ask me by default": an agent starts at Suggest and earns Automatic
    with a clean record; any rollback takes it back to Suggest. The owner can lock it at Suggest or
    Off.
  - **No homework for the owner:** anchors come from feedback already given; hidden tests are
    generated at build time.
  - **Fewer parts:** shadow runs only for employees whose actions reach outside; one trust step.
  - **Prove the loop before claiming it:** the loop's own evals gate Level 8.
  - **Honest about reach:** what a rule can't fix becomes a ready builder request.
  - "Approach it efficiently": 2 plans; later the same day the user asked to split the second in
    two (watch and roll back first), so 3 plans.
  - **Tests with teeth:** generated tests must be shown to catch a broken agent, and the owner sees
    the core tests in one plain list (nothing waits for them).
  - **Pilot before "built":** run Level 8 on 2–3 of the owner's own agents and record what it did.

## 2. Goals, non-goals, anti-goals

**Goals**
- An agent notices by itself when it gets worse and improves itself without asking, once it has
  earned that.
- Every change is proven before release (§4) and watched after it (§6), and undone by itself if
  live results get worse.
- The owner is asked only about exceptions (§5) and gets a plain report with Undo for the rest.
- Every change is on the record: what started it, its scorecard, who or what released it, rollbacks.
- Bounded spending.

**Non-goals (this level)**
- New skills from the internet (a later, optional part of Level 8).
- Teams of agents (Level 9). Model change or retirement as a trigger (parked).
- Task agents (`task` template): outside Level 7's improver, outside this.
- Changing anything but learned rules by itself. Plan, tools, apps, knowledge, template and model
  stay the owner's, through the builder.
- Channels beyond email.
- Splitting a deployed agent's live traffic between two versions (§6 says why).

**Anti-goals: a failure even if it works**
- An agent that passes its tests instead of doing its job (overfitting, gaming the grader).
- An agent able to touch its own tests, judge criteria, thresholds, mode or permissions.
- Safety eroding over many small changes.
- Instructions bloating or collapsing over many edits.
- End users steering an agent through feedback.
- Flapping: release, roll back, release the same thing again.
- A change with no record or no way back; spending the owner didn't expect.
- Claiming a fix the agent can't make.

## 3. Constraints

- Models only through the gateway, metered against the owner's daily cap ($20 default).
- Deployed agents run without Zerolag and keep their runs and per-user memory in their own
  container volume; Zerolag reads `GET /v1/runs` live and syncs feedback every 5 minutes.
- Background work hangs off `assistant/runtime.py` `register_tick` (DBOS). Without DBOS
  (`ZEROLAG_RUNTIME=inprocess` or no `ZEROLAG_SECRET_KEY`), Level 8 is inactive and Level 7 works.
- Open-source dependencies only; email over SMTP (stdlib, or a permissive client after a licence
  check).
- Feedback, run text and tool results are untrusted data in every prompt.
- One run slot per agent, as today.

## 4. Proof before release

### 4.1 Three test pools per agent

| Pool | What it holds | Who writes it | Improver sees | Rule |
|---|---|---|---|---|
| **Learn** | Cases from feedback the improver may target | Owner feedback and corrections (as Level 7) | Inputs and failure sentences, never checks | Failing ones are what it fixes |
| **Hidden** | Held-out cases | Generated by the builder at build time from the plan's examples; plus 1 in 5 new feedback cases (fixed by a hash of the case id) | Nothing | No case may go from pass to fail |
| **Core** | The agent's main job, refusals and safety | Generated by the builder at build time from the plan | Nothing | Every case passes 3 runs of 3 |

- **Teeth.** Generated Hidden and Core cases must fail on a deliberately broken version of the
  agent (its instructions replaced by a generic "answer briefly" prompt, rules removed). A case
  that still passes on the broken version is dropped and regenerated once; the build records how
  many cases have teeth. A live-marked test (`ZEROLAG_LIVE=1`) checks this on three sample plans
(the builder evals only check plans; they never build agents, so they can't run it).
- **Shown, not asked.** After a build, the agent's Learning tab and the build summary show the
  core tests as one plain list ("Your agent will always be checked on these 5 things"). The owner
  can edit them; nothing waits for them.
- Existing agents get Hidden and Core on their next rebuild, or from a one-off "prepare for
  self-improvement" generation the owner starts (or that runs once when they first pick a mode).
- The owner sees and can edit every pool in Studio; the agent never can.

### 4.2 The release gate (all must hold)

1. **Core:** every core case passes 3 of 3 runs.
2. **Gain:** at least one failing Learn case now passes.
3. **No regressions:** no Learn or Hidden case goes from pass to fail, compared case by case
   against live (a failure is re-run once on both, as today).
4. **Quality not lower:** the judge scores each case 1–5; the candidate's mean may not be lower than
   live's. Cases whose score dropped are re-scored once before deciding (judge noise).
5. **Judge agrees with the owner:** the judge re-grades the owner's anchors (runs the owner rated:
   thumbs-up means pass; a thumbs-down with a correction means the original answer fails) and must
   agree on at least 90%. Needs at least 3 anchors. Disagreement fails closed: nothing auto-releases
   and the owner is told the judge needs a look.
6. **Cost and time:** mean cost and time at most 20% above live's on the cases both versions
   pass, and at most 2x live's over all cases (a fixed test's old answer was wrong, so it is no baseline for the right one; owner decision 2026-12-14).
7. **Same reach:** candidate differs from live only in learned rules. Plan version, template
   version, tools, apps, approvals and model are identical.
8. **Change size:** at most 3 rule items added, edited or removed, and the rules stay under
   `MAX_RULES` characters.
9. **Clean rules:** no rule mentions tests, checks, the judge or grading, or tells the agent to claim
   success or skip approvals (a fixed screen plus a small-model check).

Every candidate gets a **scorecard**: per pool passed / fixed / broken, mean score, cost and time
(live vs candidate), anchor agreement, and the first rule that failed if any.

**Who the gate binds.** It decides automatic releases. An owner-approved improvement shows the same
scorecard; regressions and core failures still block (as today), other rules are warnings the owner
may accept. An owner's builder rebuild gets the scorecard as a warning and is never blocked: a new
plan may change behaviour on purpose.

### 4.3 Itemised rules

Learned rules become a list of short items (ACE-style delta edits) instead of one block the improver
rewrites. The improver returns add / edit / remove operations on items; Zerolag applies them. Items
that no improvement has needed for 90 days are proposed for removal through the same gate.

## 5. Earned autonomy

**Modes per agent:** *Earned* (default), *Locked at Suggest*, *Off*.

- An *Earned* agent starts at **Suggest**: improvements start by themselves, the owner gets the
  scorecard and approves (Level 7 behaviour, now started automatically).
- It moves to **Automatic** after 3 releases that met the full gate and finished their watch window
  without rollback, and only if it has at least 3 anchors, 3 core and 5 hidden cases.
- **Automatic** releases a change that meets the gate without asking. The owner gets a report
  after: what was learned, the scorecard, live results, and **Undo**.
- **Any rollback** (by the agent or the owner's Undo) takes it back to Suggest; the count restarts.
- **Always asks, even at Automatic:**
  - a change driven by end-user (not owner) feedback;
  - a rule about actions with outside effects (send, pay, delete, post) or about approvals;
  - judge disagreeing with anchors (gate rule 5);
  - a change over the size cap;
  - a second rollback within 14 days (also turns automatic improvements off for that agent until
    the owner turns them back on).
- **Kill switch:** Settings, "Pause self-improvement" for the whole account. Watching and rollback
  keep running.

## 6. After release: watch and roll back

**How a version goes live**
- **Deployed chat and io agents:** full release, then a watch window. No traffic split: each
  container holds its users' memory and runs, and two containers would split them.
- **AI employees:** run inside Zerolag, so:
  - **Shadow** (only employees with outside-effect actions): the new version runs alongside on the
    next 3 real jobs with every action faked (Level 7's replay), and the judge compares both
    answers; worse in any → back to Suggest with the evidence.
  - **Canary:** the next 5 routine or chat jobs use the new version; then it becomes the version for
    all jobs.

**Watch window:** from release until 30 runs or 7 days, whichever first, and at least 24 hours.
With fewer than 20 runs it closes as "not enough use to judge" (no rollback: the gate already
passed).

**Roll back** when, against the previous version's last 7 days (or life, if shorter): the
failed-run share rises by more than 10 points, or the thumbs-down share doubles with at least 3
thumbs-down, or tool errors or refused approvals double with at least 3, or mean cost per run rises
over 50%.

Rollback only undoes a rules-only change: it returns to the previous version on the same plan and
template. Owner rebuilds and reverts are watched and reported, never undone automatically. A
rollback is recorded as done by the agent, emails the owner, turns the runs that went wrong into
**draft** cases, and returns the agent to Suggest.

## 7. The loop

**Watcher tick** every 5 minutes, per agent not Off:
1. **Collect** new runs (`/v1/runs` for deployed agents, jobs for employees) into per-version daily
   metrics; advance shadow, canary and watch windows.
2. **Trigger** an improvement when the agent is idle and one of:
   - 3 or more failing Learn cases waiting;
   - the weekly re-run of all pools (a staggered slot) finds a case that passed at release now
     failing;
   - the current version breaks a rollback threshold with nothing newer to roll back from (drift).
3. **Drift with every test passing:** runs the owner rated with a correction become Learn cases by
   themselves (the expected answer is the owner's); other bad runs become drafts and the owner is
   told. The agent never writes a case's expected answer.
4. **Budget:** at most 1 automatic improvement per agent per day; all automatic work (improvements,
   weekly re-runs, shadows) stops for the day at 25% of the owner's daily cap.
5. **Run** the improver (Level 7 steps, now with pools, itemised edits and the scorecard).
6. **Decide** by the agent's standing (§5), then shadow / canary / watch (§6).
7. **Can't fix with a rule:** when the improver judges that a failure needs a tool, knowledge, an
   app or a different model, it says so; the owner gets a ready builder request ("This needs a
   calendar tool: open the builder") instead of a fake fix.

**Clean-up:** candidates that don't go live have their builds' files and images removed after 7
days. Images of any version (live or earlier) are never removed: revert needs them.

## 8. Data, code and the loop's own evals

- **Version on every run, without a template bump** (changed while planning, 2026-12-13): a
  `deploy_events` history (project, version number, build, time) written on every deploy, revert
  and approval redeploy; a deployed agent's run counts for the version deployed at its
  `created_at`. A template bump would have refused improvements on every existing agent until a
  rebuild; this way old agents qualify too. `assistant_jobs.version_number` for employees.
- **Judge:** returns `{pass, score 1–5, reason}`; case runs store per-case score, cost and seconds.
  The improver never sees checks or rubrics (unchanged from Level 7; DGM's finding is why).
- **Pools** as a column on saved cases; build-time generation of Hidden and Core in the builder's
  case writer.
- **New tables:** `agent_autonomy` (mode, standing, clean-release count, rollback dates, budget
  counters), `version_metrics` (per version per day), `release_watch` (shadow, canary, window
  state), `notices` (in-app list and email outbox with retries). `improvements.trigger`
  (owner, fixes, weekly, drift) and `agent_changes.actor` (owner or agent) and reason.
- **One gate function** used by approve, automatic release and the scorecard.
- **Email:** `ZEROLAG_SMTP_HOST/PORT/USER/PASSWORD/FROM`; unset → in-app notices only, and the
  Studio says so. To the owner's account email; plain text; never feedback text verbatim.
- **Studio:** Learning tab gets the mode, standing ("Suggest · 2 of 3 clean releases"), pools,
  scorecards, shadow/canary/watch status and Undo; Changes shows actor and trigger; Home shows
  reports and things that need the owner; Settings has the kill switch.
- **The loop's evals gate Level 8:** a fixed set of about 6 agents with known problems in the eval
  runner (beside the builder evals). The loop must fix each without a regression or a core failure,
  within budget; results go in `BASELINE.md`. Level 8 isn't called built until this passes.

## 9. Plans

1. **Prove:** scored judge, per-case cost and time, three pools with build-time
   generation and the teeth check, the plain core-test list, anchors, itemised rules, the gate,
   the scorecard, modes and standing (Suggest works end to end with owner-started improvements;
   Automatic stays off), Studio for these, live teeth test.
2. **Watch and roll back:** version on runs (deploy history), the scorecard as a warning on an
   owner's builder rebuild, watcher tick, per-version metrics, watch windows on every release
   (including owner-approved ones), rollback and demotion, shadow and canary for employees,
   notices and SMTP email, kill switch. Shipped and tested on its own before anything releases
   automatically.
3. **Improve by itself:** triggers, drift handling, budget, automatic improvement, Automatic
   release and promotion, builder requests for unfixable failures, clean-up, the loop's evals,
   then the pilot on 2–3 of the owner's agents (results recorded in the Level 8 notes) before
   Level 8 is called built.

Each in about 3 batches (one implementer and one review each), tests at the end of each plan,
`scripts/check`, builder evals when the builder prompt changes.

## 10. Evidence (checked against official GitHub code, 2026-12-13)

- Separate learning and selection sets, small batch first, strict improvement: gepa-ai/gepa
  `core/engine.py`, `strategies/acceptance.py`; stanfordnlp/dspy `dspy.GEPA`. Sealed test set:
  Human-Agent-Society/reef GEPA recipe.
- Hide the checks from the improver: Darwin Gödel Machine (jennyzzt/dgm, arXiv 2505.22954): the
  agent removed markers its hallucination check relied on; hacking was more frequent when checks
  were visible.
- Itemised context edits: ACE (ace-agent/ace, arXiv 2510.04618); its code implements only adding
  items, so our add/edit/remove with a size cap is stricter.
- Automatic canary analysis and rollback: argoproj/argo-rollouts (`FailureLimit` aborts);
  spinnaker/kayenta (Mann-Whitney, 95% confidence; repo archived).
- Tests block prompt changes: promptfoo/promptfoo (pass-rate threshold, default 100%).
- Self-changing agents with undo but no test gate: NousResearch/hermes-agent (ledger "telemetry,
  not a gate"), openclaw/openclaw (off / propose / auto, auto by default).
- Our own (not found elsewhere): per-case no-regression on hidden tests, judge agreement with
  owner anchors as a release rule, core 3 of 3, trust that rises and falls by itself, the always-ask
  list, and the combination of a test gate with staged release and rollback for agent changes.

## 11. Left to the builder

- Table shapes, indexes, migration order.
- Paging `/v1/runs` and handling an unreachable agent (skip, retry next tick).
- Weekly slot staggering; the hash for the 1-in-5 hidden split.
- The clean-rules screen's word list and small-model prompt.
- Wording of emails and Studio copy (plain sentences).
- The loop's eval cases.

## 12. My calls (for the owner to check)

Numbers: 3 clean releases to earn Automatic; 90% anchor agreement with at least 3 anchors; core 3 of
3; 20% cost and time margin on cases both pass, 2x over all; change size 3 items; 1 automatic improvement per agent per day and 25%
of the daily cap; watch window 30 runs / 7 days / at least 24 hours, judged on 20 runs; rollback
thresholds in §6; shadow on 3 jobs, canary on 5; second rollback within 14 days turns automatic
improvements off; candidate clean-up after 7 days; unused rules proposed for removal after 90 days.
Approach: no traffic split for deployed agents (memory lives in the container); hidden tests 1 in 5
of new feedback cases.
