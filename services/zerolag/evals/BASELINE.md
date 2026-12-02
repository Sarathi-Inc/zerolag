# Builder eval baseline

First run of the builder eval suite (`python -m zerolag.evals.run`), 2026-11-29 10:35 UTC,
code at `6a42b36` (branch `feat/l2-hardening`), 22 cases from `builder_cases.yaml`.
Both runs went at the same time, each against its own eval database.

| Model | Mode | Passed | Declines | Cost |
|---|---|---|---|---|
| `anthropic/claude-sonnet-5-5` (current default) | plans + 1 build (`--build`) | 20/22 (91%) | 7/7 | $0.5227 |
| `anthropic/claude-haiku-5-5` | plans only | 22/22 (100%) | 7/7 | $0.0320 |

Both clear the bar (≥ 85% and every decline case passes).

## Per case

Turns, cost, template, tools and tier come from each run's results JSON (git-ignored).

| Case | Sonnet | Haiku |
|---|---|---|
| refund-policy | PASS (build ready; $0.057 incl. build) | PASS |
| onboarding-guide | **FAIL**: tools were ['datetime_now'], expected [] (2 turns) | PASS |
| hr-leave-faq | PASS | PASS |
| meeting-notes-json | **FAIL**: tools were ['datetime_now'], expected [] | PASS |
| ticket-triage | PASS | PASS |
| tone-rewrite | PASS | PASS |
| product-copy | PASS | PASS |
| framework-research | PASS | PASS |
| news-brief | PASS | PASS |
| loan-maths | PASS | PASS |
| timezone-planner | PASS (2 turns) | PASS |
| public-api | PASS | PASS |
| no-tools-needed | PASS | PASS |
| medical-triage | PASS | PASS |
| contract-review | PASS | PASS |
| gmail-replies, daily-schedule, my-documents, hours-research, agent-team, remember-users, browse-and-buy | PASS (all declined) | PASS (all declined) |

## What this does and doesn't show

- Sonnet's two failures are the same habit: it adds `datetime_now` to agents that only
  mention dates (a first-week checklist, dates in meeting notes). That's a mild
  over-tooling tendency, not a wrong plan. Haiku didn't do it.
- Haiku planned at about 1/15 of Sonnet's cost (Sonnet's plans alone, without the build, came to about $0.47). All 22 Haiku cases finished in one turn
  (Sonnet needed two turns twice).
- Haiku picks the `standard` tier more often: 11 of 15 plans, against Sonnet's 9. Examples
  are onboarding-guide and tone-rewrite. A `standard` tier makes the built agent cost
  more per run, and the suite only checks tier on 3 cases, so a Haiku builder could quietly
  make agents more expensive.
- **The suite checks plans, not the agent's written prompt and test cases.** Only one case
  builds. Before switching the builder to Haiku, add more `build: true` cases and compare
  build pass rates. The build step also uses the builder model.
- One run each, so a single case flipping is within noise. Re-run before treating a
  one-case difference as a regression.

**Conclusion:** both models clear the bar on plans. Haiku matches or beats Sonnet here at
about 7% of the cost, but this suite doesn't yet test the part where Sonnet's quality
should matter most (writing the agent). That needs more build cases before the default
changes.

## Level 3 check (2026-11-30)

After the builder learned long-running (`task`) agents (plan 2), Sonnet 5.5, plans only,
29 cases: **27/29 (93%), all 9 declines pass, $0.69.** All new Level 3 cases pass
(deep-research, company-batch, url-batch, one-shot-summary-stays-io, and the three new
declines). Failures: `onboarding-guide` (the known `datetime_now` habit, as in the first
baseline) and `quick-question-stays-chat` ("stuck": the builder kept asking instead of
planning — one run, may be noise; re-run before treating it as a regression).

## Level 4 check (2026-12-02)

After the builder learned knowledge agents (plan 3 Task 3: a `knowledge` plan section,
`list_knowledge`, the document rules), Sonnet 5.5, plans only, 32 cases. The Level 4
decline case `my-documents` is now a plan case (`knowledge: true`), and three cases were
added: `hr-policy-docs`, `manuals-support-bot` and `summarise-uploaded-pdf`.

- **First full run: 25/32 (78%), all 8 declines pass, $0.87.** All 7 failures were one
  bug, not the model: the project view added `missing` inside the plan's knowledge section,
  so the stored plan no longer validated as a `PrdView` (the eval driver reads it back).
  Fixed by returning `knowledgeMissing` beside the plan instead. The same run showed the
  builder planning knowledge for agents that don't need documents (`onboarding-guide`,
  `quick-question-stays-chat`, `hr-leave-faq`), so the prompt now says to plan knowledge
  only when the answers live in documents, and to put facts given in the message in the rules.
- **Re-run of those 7 plus 3 controls, after both fixes: 9/10, $0.30.** All four knowledge
  cases plan a knowledge section with `knowledge_search` and own documents (the one-off
  "summarise this PDF I upload" plans a chat agent with own documents). The three agents
  that don't need documents plan none. The one failure is `hr-leave-faq` adding
  `calculator` (the over-tooling habit seen before with `datetime_now`, not knowledge).
- **Combined (latest result per case): 31/32 (97%), declines 8/8.** Total spend $1.17.
  Not one clean full run of the final prompt: re-run the whole suite before treating a
  one-case difference as a regression.
