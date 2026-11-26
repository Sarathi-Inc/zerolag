# 0023. The builder: reliable multi-turn editing

- Status: proposed
- Date: 2026-11-26
- Amends: ADR 0013 §1–§2 (the roles and the repair loop)

## Context

The builder (ADR 0013) is good at a first draft and poor at every turn after it. One real session on the local stack, building an IT-help chat agent (2026-11-26, four turns, 1.55 credits):

| Turn | The user said | Steps kept | Tests kept | Result |
| --- | --- | --- | --- | --- |
| 2 | "a channel" (an answer) | 17 new | 12 new | valid, 12 of 12 tests pass: **publishable** |
| 3 | "slack channel" (an answer) | 17 of 17 | **3 of 12** | 11 of 12: a new test fails |
| 4 | "can you fix the issue?" | **6 of 17** (16 new) | 1 of 12 | 2 warnings publishing refuses; 3 repairs failed |

The product rule is: **the builder may ask product questions; technical problems are its own to solve.** Every turn after the first broke it:

1. **Each turn starts from nothing.** The repair loop's baseline (`draft` in `BuilderPipeline.turn`) is empty when a turn begins, not the accepted draft. So:
   - the spec writer, told to leave tests out, returns a draft "without tests", and the prompt writer and the test writer run again from scratch: new instructions, new tests, new failures;
   - **the no-weakening guard compares the first candidate with nothing**: turn 3 dropped nine of twelve tests and turn 4 changed the approvals, and the guard refused neither.
2. **Every turn re-plans.** Intake and the planner run on every message. A terse answer or a vague "fix it" yields a fresh plan, and the spec writer follows it over "keep the previous draft": turn 4 replaced 16 of 17 steps.
3. **A worse draft replaces a better one.** A candidate the guard accepts becomes the draft, whether or not it validates or passes as many tests. The publishable turn-2 draft was lost, and the UI can't restore it.
4. **Repairs can't act on what they're told.** The validator said "nodes.read_memory.output may be absent; make sure the receiving field is optional". For a model step, there is no field to make optional, so the repair invented one (`input_schema`), which the format refuses. The spec-format skill doesn't teach the pattern that works (a transform whose output makes the field optional). Repairs spent their budget on problems earlier repairs introduced (a quoting slip, a placeholder ID, `side_effects` on platform actions), and nothing noticed the same problem surviving twice.
5. **Questions run out, so facts become guesses.** "At most one round of questions a session" (#166) is right against a model that asks forever, but when an answer ("a channel") didn't settle a fact, the builder couldn't ask again. It wrote a placeholder channel ID instead, which the validator refused: a product fact turned into a technical failure.
6. **The user gets the technical failure.** ADR 0013 §2: when repairs run out, "the builder shows the user the failing requirement and asks". The reply said "the validator found 2 problem(s)", next to a real product question.

Also seen: the test writer asserted behaviour no requirement or plan stated (a failed memory lookup continues); intake rewrote unrelated requirements from a two-word answer (the escalation's approval changed); the builder overrode a stated requirement with a platform rule (an approval before every side effect) and mentioned it in passing; and the first evaluation (`docs/evals/builder.md`) only measures single requests, so none of this showed.

## Decision

### 1. A turn edits the accepted draft

- **The turn's baseline is the session's accepted draft** (`state.draft`), from the first candidate on. The guard compares every candidate with it, across turns as within one.
- **Tests carry forward.** The spec writer still leaves them out; the code puts the baseline's tests back on the candidate. The test writer runs on a first draft, and afterwards only to **add** tests for behaviour the turn added or changed (it is told which steps those are). An existing test changes only through test repair, or when the user's message changed the behaviour it checks; the guard's rules for tests are unchanged.
- **Prompts carry forward.** The prompt writer runs only for model steps that are new, or whose `input` changed.

### 2. Re-plan only for a new capability

Intake classifies each message after the first:

| Kind | Example | What runs |
| --- | --- | --- |
| **answer** | "a channel" | intake updates only the requirements the questions were about; the spec writer edits the draft |
| **change** | "make the reply shorter", "post to #it-help instead" | the spec writer edits the draft; no re-plan |
| **capability** | "also handle email" | the connector picker and the planner run, given the current plan; the spec writer edits the draft |
| **fix** | "fix the issue" | no new requirements; the repair loop runs on the baseline |

Intake answers with requirements **as a change to `requirements_so_far`**: a requirement the message didn't touch stays word for word. The kind is checked in code where it can be (an answer must follow a question).

### 3. Never go backwards

- A candidate replaces the baseline only if it is **no worse**, measured on **one fixed set of tests**: the baseline's, plus any added this turn, minus any the user's message retired. Worse means, in order: more validation errors, more warnings, more failing tests. Within a turn, the best candidate so far is kept, not the last.
- If no candidate is at least as good, the turn **keeps the baseline** and says, in product terms, what it couldn't do yet.
- The UI lists each turn's draft and can **restore** one. Restoring is a turn of its own, so the history stays whole.

### 4. Repairs that can act

- **Every validator issue says how to fix it.** Issues gain a `hint`, written once per issue code. For example, `optional_reference_unchecked` says: "add a transform step that makes the field optional, and refer to its output". The repair gets the hint with the message.
- **Mechanical issues are fixed in code,** without a model call, where the fix is certain: `side_effects` on a platform action is dropped; a field the format doesn't have is reported with the fields it does have.
- **The spec-format skill teaches the patterns:** a step whose failure shouldn't stop the run gets `on_failure`; a result that may be absent reaches a model step through a transform whose output schema makes it optional; a value only known when the agent runs (a channel ID) is looked up then, or is an input, and **never a placeholder**. As a reviewed builder skill, it gets a new version and its hash in `reviewed.yaml`.
- **No progress, new approach.** A problem that survives a repair is retried with its hint and the matching skill section quoted, not the same words again. Problems a repair introduced are fixed before the original ones are retried. The turn stops early when an attempt changes nothing.

### 5. Product questions, setup tasks, policy

The builder's reply has, at most, three parts, in this order:

- **Questions: product facts only.** One round of questions a session stays the rule, with one exception: a fact a reply didn't settle may be asked once more, by itself. Technology, schemas and validation are never questions.
- **Before it can run: setup, not questions.** Things an admin or the user does outside the builder (connect Slack, register a webhook for `agent.emit`, give someone the approver role) are a checklist, shown in the Publish tab as a readiness check. They never fail a draft.
- **Platform policy, stated.** When the platform overrides a stated requirement (an approval before every side effect), the reply says so plainly as a rule of the platform, not in passing.

When repairs run out, the reply never lists validator messages. It says the baseline is kept, and what it couldn't do, in product terms. The details stay in the Checks tab. **This replaces ADR 0013 §2's "shows the user the failing requirement and asks".**

### 6. Tests come from requirements and the plan

The test writer asserts only behaviour the requirements or the plan state. Failure routes are decided once, in the plan ("if `read_memory` fails: carry on without it"), and the spec writer and the test writer both follow it. A test that expects what neither says is the test's fault, and goes to test repair.

### 7. Multi-turn evaluation

`evals/builder/sessions.yaml` adds scripted multi-turn sessions to the evaluation: a terse answer; "fix it"; a change; a capability added mid-session; a lookup that can fail; a value only known at run time. The session above is the first case. A session passes when:

- every turn that starts publishable ends publishable;
- no step or test the message didn't concern changes;
- no reply contains a validator message or a technical question.

`docs/evals/builder.md` reports it beside the single-request results. A change to the builder's roles or skills runs it.

## Consequences

- Turns after the first are cheaper: no re-plan and no new tests or prompts unless something new needs them. The session above spent about 0.4 credits a turn mostly redoing work.
- The guard finally protects tests and approvals across turns, as ADR 0013 intended.
- Intake does more: a kind, and a change to the requirements. A misclassified "capability" costs a re-plan, which is today's behaviour. A misclassified "answer" is caught by the code check.
- "No worse" can keep an old draft when the user wanted a change that breaks a test. The test retired by the user's message (§3) covers that case; when intake misses it, the reply says what it couldn't change.
- The spec-format skill changes, and needs a review.
- Validator `hint`s are part of the validator's output, and the same ones show in `agent-spec validate`.

## Implementation

In order, each its own issue in the phase "Builder reliability":

1. §1: each turn edits the accepted draft; tests, prompts and the guard carry across turns.
2. §7: the multi-turn evaluation, run once now: its numbers, with item 1 in, are the baseline every later item is judged by.
3. §3: never go backwards, and restore a turn's draft from the UI.
4. §4: validator hints, mechanical fixes in code, the spec-format patterns, and no-progress repairs.
5. §2 and §6: kinds of turn, requirements as a change, and tests from the requirements and the plan.
6. §5: follow-up questions for unsettled facts, the readiness checklist, and policy stated.
