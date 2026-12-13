# Final fix report: Level 8 plan 1 "Prove" (whole-branch review)

Branch `feat/l8-plan1`. Fixes for I1, A5, B3 and New Minor 1 of `final-review.md`.

## I1 (Important): generated cases checked against the real agent; core blocks only what live passes

### (a) `autonomy/pools.py`
- `teeth` and the new `holds` share `_run_on(..., broken=bool)`. It uses the same mechanics as before: a built agent runs through `run_cases` on the current version's files, with `prompt.md` replaced by `BROKEN_PROMPT` when `broken`. An AI employee is replayed with the current plan and the version's learned rules; when `broken`, it gets `BROKEN_PROMPT` and no rules.
- `holds(cases)` checks each case on the current version. It is true only when the case passes there and no document check was skipped.
- `proven(cases)` returns the cases that fail on the broken agent and pass on the real one. Only cases with teeth run on the real agent, so the extra run covers just those.
- `_generate` keeps `proven` cases. A case that fails on the real agent counts toward the write-once-more path, the same as a toothless one. Run slot handling, partial writing and `_store` are unchanged.
- Tests (`test_level8_pool_generation.py`):
  - `test_a_case_failing_on_the_real_agent_is_not_kept`
  - `test_only_cases_with_teeth_run_on_the_real_agent`
  - `test_holds_runs_a_build_agent_as_it_is`
  - `test_holds_replays_an_employee_with_its_plan_and_rules`
  - `_fake` now also fakes `holds`, defaulting to every case passing.
- RED: `AttributeError: ... has no attribute 'holds'`. GREEN: 24 passed. After that, a guard so `holds` isn't called on an empty list.

### (b) `improve/gate.py`, `improve/routes.py`
- Rule `core` now fails only for a core entry that live passes and the candidate breaks (`_broken`).
- New rule `core_live` is a warning the owner can accept, not a block. It is in `RULES` right after `core`, with the text "a core test fails on the live version too". It fails when a core entry fails on both live and candidate. The scorecard records `core.failingLive: int`.
- `_retryable(row, card=None)`: from review, retry is offered for a `core` rule only when the scorecard shows a core case the candidate broke (`pools.core.broken > 0`; offered as before when there is no scorecard). A `core_live` proposal is not retryable unless it has regressions. Both the JSON (`canRetry`) and the retry route pass the scorecard.
- Studio: `scorecard.tsx` adds `core_live` to `RULE_TEXT` (non-blocking). The Core row adds "· N fails on the live version too". `Scorecard.core.failingLive?` is added to the type.
- Tests:
  - `test_level8_gate.py`:
    - `test_core_fails_when_live_passes_and_candidate_fails`
    - `test_core_failing_on_live_too_is_only_a_warning`
    - `test_core_failing_on_live_too_can_be_approved_with_a_warning`, through HTTP: canApprove true, canRetry false, retry 409, approve needs acceptWarnings and then succeeds with 200.
    - Rule-order test updated.
  - `scorecard.test.tsx`: "says when core tests fail on the live version too, as a warning".
- RED: 4 gate tests failed (rule order, missing `failingLive`, `core_live`) and 1 Studio test failed. GREEN: 34 gate tests passed, 9 scorecard tests passed.

## A5: NOTHING_TO_LEARN wording
- `improve/run.py`: "Only hidden or core tests fail, and the improver doesn't see those. Add feedback or edit the tests."
- Test: `test_only_hidden_and_core_failing_is_nothing_to_learn` asserts the exact sentence. RED: 1 failed. GREEN: passed.

## B3: screen word stems
- `improve/screen.py` spells out each word's inflections: test(s/ed/ing/er/ers), check(s/ed/ing/er/ers), judge/judges/judged/judging, grader(s)/graded/grading, rubric(s), score/scores/scored/scoring, evaluat*.
- "testimony", "checkout", "judgment" and "grade level" pass the screen.
- Tests (`test_level8_rules.py`):
  - 9 new cases in `test_screen_drops_rules_about_tests`
  - `test_fixed_screen_leaves_unrelated_words_alone` (4 cases)
- RED: 8 failed ("score well" already matched). GREEN: 45 passed. `test_bad_ops_and_dropped_rules_can_be_retried` calls `_retryable(row)`, so `card` defaults to None.

## New Minor 1: busy slot status
- `set_status`/`_quiet_status` take `unless=`. When `generate_pools` can't reserve the slot, it writes `none` unless the status is already `generating`. The prepare and PUT routes, and `generate_pools` itself, set `generating` only while holding the slot for a pool generation. So a generation keeps `generating`, and Studio keeps polling.
- A saved run or an improvement holding the slot still sets the status back to `none`, so the next trigger retries. Studio shows no message for `none`, so no Studio copy changed.
- Test: `test_busy_slot_held_by_a_generation_keeps_status_generating`. The existing `test_busy_slot_sets_status_back_to_none` still passes. RED: 1 failed. GREEN: 25 passed.

## Focused tests
`test_level8_gate.py test_level8_pool_generation.py test_level8_run_pools.py test_level8_rules.py test_improve_api.py`: 134 passed. Studio `scorecard.test.tsx self-improvement.test.tsx`: 18 passed.

## scripts/check
Passed (exit 0), ~38 min, from the worktree root with node@24.
- ruff check and format: clean.
- Service tests: 2863 passed, 16 skipped.
- Template tests: 230 passed, 1 skipped (13 deselected), plus 41 passed, plus 605 passed, 33 skipped.
- Studio: lint and typecheck clean; vitest 52 files, 493 tests passed.

## Notes
- New rule key `core_live` is non-blocking. `gate_passed` is False for such a proposal, so plan 3 Automatic won't release it on its own.
- Studio's `RULE_TEXT`/`BLOCKING` copies were updated by hand (deferred minor C8 still stands).
