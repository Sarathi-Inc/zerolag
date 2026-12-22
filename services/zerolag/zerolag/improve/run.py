"""An improvement run, in the background: measure the live version on the saved tests, ask the
improver for new learned rules, build a hidden candidate with them, measure it, re-check the
cases it seems to break, and store the proposal for the owner's review. An AI employee has no
build: its live version and its candidate are its plan replayed with the current and the new
rules (`versions.runs.run_saved` with no build).

It holds the agent's one run slot (shared with saved test runs, `versions.runs`). Each step sets
`stage` and commits in a short session; no session is held across a model call, a build or a
case run. A pass on a retry (attempt > 1) reuses the stored live results, and runs the live
version only on cases saved since.

Pools (Level 8): the improver is shown Learn cases only; Hidden and Core failures never reach
its prompt. Core cases run three times on the candidate and pass only if every run passes
cleanly (a pass on a rerun, flaky, counts as a failed run).

The release gate (Level 8, `improve.gate`) then decides the proposal and builds its scorecard:
a candidate that scores lower on a case is scored once more on both replies first, and the
owner's own ratings (anchors) check that the scorer agrees with them. A core failure fails
the gate's `core` rule; `regressions` counts only Learn and Hidden cases that broke."""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

import yaml
from sqlalchemy import select

from zerolag.assistant.runtime import seal
from zerolag.autonomy import notices
from zerolag.builder.models import Project
from zerolag.connections.crypto import ConnectionsError
from zerolag.employees.identity import NotAnEmployee, load_plan
from zerolag.employees.prompt import system_prompt
from zerolag.feedback import store as feedback_store
from zerolag.feedback.models import FeedbackItem
from zerolag.generate.build import (
    TEMPLATE_FIRST_MESSAGE,
    BuildConflict,
    build_candidate,
    on_latest_template,
)
from zerolag.generate.cases import owner_criteria
from zerolag.generate.models import Build
from zerolag.generate.rules import apply_ops, join_items, join_rules, rule_items, split_rules
from zerolag.generate.runner import CapReached, SearchUnavailable, StartFailed
from zerolag.generate.templates import SLOT_PATHS
from zerolag.improve import store
from zerolag.improve.anchors import anchor_agreement, load_anchors
from zerolag.improve.gate import GateInputs, evaluate_gate
from zerolag.improve.improver import (
    CannotImprove,
    CannotWithRules,
    FailingCase,
    Proposal,
    propose,
    shown_failures,
)
from zerolag.improve.models import PEOPLE, Improvement
from zerolag.proxy.tokens import run_acting_for
from zerolag.runtime import agents, images
from zerolag.versions import cases as saved
from zerolag.versions import runs
from zerolag.versions.models import CASE_POOLS, AgentVersion
from zerolag.versions.runs import run_saved
from zerolag.versions.score import score_reply

log = logging.getLogger(__name__)

INTERRUPTED = "The improvement was interrupted."
FAILED = "The improvement couldn't finish."
NOTHING_TO_IMPROVE = "Every saved test already passes, so there is nothing to improve."
NOTHING_TO_TIDY = "The rule to remove has changed since, so there is nothing to tidy."
NOTHING_TO_LEARN = (
    "Only hidden or core tests fail, and the improver doesn't see those. "
    "Add feedback or edit the tests."
)
CORE_RUNS = 3  # a core case passes only when every one of these candidate runs passes cleanly
CORE_NOT_STEADY = "It didn't pass all 3 runs on the candidate."

# An improvement the agent started that rules can't fix: the owner hears it needs the builder
# (never the improver's reason, which is model text shown only in Zerolag).
BUILDER_REQUEST_TITLE = "{name} needs a change only the builder can make"
BUILDER_REQUEST_BODY = (
    "Zerolag couldn't fix {name}'s failing tests with learned rules. "
    "Open the builder to change its plan."
)
# A built chat or io agent's plan can't be changed in the builder yet: the request is in Zerolag.
BUILDER_REQUEST_BODY_BUILT = (
    "Zerolag couldn't fix {name}'s failing tests with learned rules. See the request in Zerolag."
)

STAGE_LIVE = "Running the saved tests on v{n}"
STAGE_RULES = "Writing new rules"
STAGE_BUILD = "Building the candidate"
STAGE_CANDIDATE = "Running the saved tests on the candidate"
STAGE_RECHECK = "Checking differences again"
STAGE_GATE = "Checking the proposal against the release standard"

_tasks: dict[str, "asyncio.Task[None]"] = {}  # project id -> its improvement task
_deciding: set["asyncio.Task[None]"] = set()  # proposals being released or left for the owner
_deciding_ids: set[str] = set()  # their improvement ids


def payer_kw(payer_id: str | None) -> dict[str, str]:
    """`payer_id=…` for a co-editor's improvement (or its runs of the saved tests); nothing
    for the owner's, whose calls stay as they always were."""
    return {"payer_id": payer_id} if payer_id is not None else {}


class _Fail(Exception):
    """Ends the run as failed; str(e) is the plain sentence."""


class _Gone(Exception):
    """The row is gone or no longer running (the agent was deleted, or it was closed)."""


def start(
    app: Any,
    improvement_id: str,
    project_id: str,
    personal_token_id: str | None = None,
    payer_id: str | None = None,
) -> None:
    """Run in the background; the caller holds the agent's run slot, which the run releases.
    Serves the first attempt and retries alike: the run reads `attempt` from the row.
    `personal_token_id`: the personal token that started it (its spend counts toward the
    token's cap). `payer_id`: the co-editor who pressed Improve or Retry (its model calls are
    on their account and caps); None: the owner's (their own, and automatic improvement)."""
    task = asyncio.create_task(
        run_acting_for(personal_token_id, _run(app, improvement_id, payer_id))
    )
    _tasks[project_id] = task  # a strong reference while it runs

    def _done(t: "asyncio.Task[None]") -> None:
        if _tasks.get(project_id) is t:
            del _tasks[project_id]
        runs.release(project_id)  # also for a task cancelled before its body ran

    task.add_done_callback(_done)


async def wait_idle() -> None:
    """Wait for every improvement going in this process (tests)."""
    while _tasks or _deciding:
        await asyncio.gather(*list(_tasks.values()), *list(_deciding), return_exceptions=True)


async def cancel(project_id: str) -> bool:
    """Cancel the agent's running improvement and wait for it to record itself as interrupted.
    False when none was running here."""
    task = _tasks.get(project_id)
    if task is None or task.done():
        return False
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return True


async def stop_all() -> None:
    """Cancel every running improvement and wait for them (app shutdown). Each records itself
    as interrupted; a candidate build it was awaiting records itself too."""
    tasks = list(_tasks.values()) + list(_deciding)
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def end_if_interrupted(row: Improvement) -> bool:
    """End a `running` row that no run in this process can own (a restart cut it off): it
    reads failed and the agent's run slot is free. True when it was changed; the caller
    commits."""
    if row.status != "running" or runs.busy(row.project_id):
        return False
    row.status, row.error, row.stage = "failed", INTERRUPTED, None
    row.finished_at = datetime.now(UTC)
    return True


# --- storing progress ---------------------------------------------------------------------------


async def _update(app: Any, improvement_id: str, **fields: Any) -> None:
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, improvement_id)
        if row is None or row.status != "running":
            raise _Gone()
        for k, v in fields.items():
            setattr(row, k, v)
        await s.commit()


async def _fail(
    app: Any, improvement_id: str, error: str, builder_request: str | None = None
) -> None:
    """End the run as failed with `error`. With `builder_request` (rules can't fix it), keep
    the improver's reason for the owner's builder request, and when the agent started it by
    itself, tell the owner it needs the builder."""
    try:
        async with app.state.sessionmaker() as s:
            row = await s.get(Improvement, improvement_id)
            if row is None or row.status != "running":
                return
            row.status, row.error, row.stage = "failed", error, None
            row.finished_at = datetime.now(UTC)
            if builder_request is not None:
                row.builder_request = builder_request
                if row.trigger not in PEOPLE:  # the agent started it by itself
                    name = (
                        await s.scalar(select(Project.title).where(Project.id == row.project_id))
                        or "Your agent"
                    )
                    base = await s.get(AgentVersion, row.base_version_id)
                    employee = base is not None and base.build_id is None
                    body = BUILDER_REQUEST_BODY if employee else BUILDER_REQUEST_BODY_BUILT
                    await notices.add(
                        s,
                        row.owner_id,
                        row.project_id,
                        "builder_request",
                        BUILDER_REQUEST_TITLE.format(name=name),
                        body.format(name=name),
                        True,
                        settings=app.state.settings,
                    )
            await s.commit()
    except Exception:
        # The row stays `running`; a read finds no run here and ends it as interrupted.
        log.exception("could not store the failure of improvement %s", improvement_id)


# --- the run ------------------------------------------------------------------------------------


async def _run(app: Any, improvement_id: str, payer_id: str | None = None) -> None:
    try:
        await _improve(app, improvement_id, payer_id)
    except _Gone:
        return
    except CannotWithRules as e:
        await _fail(app, improvement_id, str(e), builder_request=e.reason)
    except (
        _Fail,
        CannotImprove,
        CapReached,
        StartFailed,
        SearchUnavailable,
        ConnectionsError,
        BuildConflict,
        TimeoutError,  # run_saved's own deadline, with its sentence
    ) as e:
        await _fail(app, improvement_id, str(e) or FAILED)
        if isinstance(e, _Fail) and str(e) == NOTHING_TO_IMPROVE:
            await _nothing_to_improve(app, improvement_id)
    except asyncio.CancelledError:  # a shutdown or a close: end the row, then let it go on
        await asyncio.shield(_fail(app, improvement_id, INTERRUPTED))
        raise
    except Exception:
        log.exception("improvement %s failed", improvement_id)
        await _fail(app, improvement_id, FAILED)


async def _nothing_to_improve(app: Any, improvement_id: str) -> None:
    """A drift improvement found every saved test passing: the loop hands the owner their own
    corrections as tests and a few bad runs to look at (`autonomy.loop.handle_quiet_drift`)."""
    from zerolag.autonomy import loop  # it starts improvements, which import this module

    try:
        async with app.state.sessionmaker() as s:
            row = await s.get(Improvement, improvement_id)
            trigger, project_id = (row.trigger, row.project_id) if row else (None, None)
            await s.commit()
        if trigger == "drift" and project_id is not None:
            await loop.handle_quiet_drift(app, project_id, datetime.now(UTC))
    except Exception:
        log.exception("drift of improvement %s couldn't be handed to the owner", improvement_id)


def _pool(value: Any) -> str:
    """A result's pool; one without a known pool (older results) is a Learn case."""
    return value if value in CASE_POOLS else "learn"


def _live_entries(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A run's results as entries: {caseId, input, passed, failures, flaky, pool, score, cost,
    seconds, output} (the measures None when unknown; the reply is never stored)."""
    return [
        {
            "caseId": r["caseId"],
            "input": r["input"],
            "passed": bool(r["passed"]),
            "failures": list(r.get("failures") or []),
            "flaky": bool(r.get("flaky")),
            "pool": _pool(r.get("pool")),
            "score": r.get("score"),
            "cost": r.get("cost_usd"),
            "seconds": r.get("seconds"),
            "output": r.get("output") if isinstance(r.get("output"), str) else None,
        }
        for r in results
    ]


def _comparison(
    live: list[dict[str, Any]], candidate: dict[str, dict[str, Any]] | None
) -> list[dict[str, Any]]:
    """The sealed per-case results. `failures` are the live version's when it fails the case,
    otherwise the candidate's (so a regression shows what broke). Each carries its pool and
    both sides' score, cost and seconds; a core case its candidate runs (`coreRuns`)."""
    out = []
    for e in live:
        c = (candidate or {}).get(e["caseId"])
        cand_ok = bool(c and c["passed"])
        regression = bool(c and c.get("regression"))
        failures = e["failures"] if not e["passed"] else (c["failures"] if c else [])
        entry = {
            "caseId": e["caseId"],
            "input": e["input"],
            "live": e["passed"],
            "candidate": cand_ok,
            "regression": regression,
            "failures": failures,
            "pool": e["pool"],
            "liveScore": e.get("score"),
            "candidateScore": c.get("score") if c else None,
            "liveCost": e.get("cost"),
            "candidateCost": c.get("cost") if c else None,
            "liveSeconds": e.get("seconds"),
            "candidateSeconds": c.get("seconds") if c else None,
        }
        if c and "coreRuns" in c:
            entry["coreRuns"] = list(c["coreRuns"])
        out.append(entry)
    return out


def _core_verdict(runs_of_case: list[dict[str, Any]]) -> tuple[list[bool], list[str]]:
    """A core case's candidate runs as ([clean pass per run], failures). A run missing from a
    re-run counts as failed; a flaky pass is a failed run."""
    clean = [bool(r["passed"]) and not r["flaky"] for r in runs_of_case]
    clean += [False] * (CORE_RUNS - len(clean))
    failures = next((r["failures"] for r in runs_of_case if not r["passed"]), [])
    if not all(clean) and not failures:
        failures = [CORE_NOT_STEADY]
    return clean, failures


def _stored(app: Any, row: Improvement) -> list[dict[str, Any]] | None:
    if row.results_ciphertext is None:
        return None
    data = feedback_store.open_sealed(row.results_ciphertext, app.state.settings)
    if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
        return None
    return data


async def _corrections(app: Any, project_id: str, case_ids: list[str]) -> dict[str, list[str]]:
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        linked = await store.linked_feedback(db, project_id, case_ids)
        out: dict[str, list[str]] = {}
        for cid, items in linked.items():
            texts = []
            for item in items:
                text = feedback_store.content_of(item, settings).get("correction")
                if isinstance(text, str) and text.strip():
                    texts.append(text)
            out[cid] = texts
    return out


async def _improve(app: Any, improvement_id: str, payer_id: str | None = None) -> None:
    async with app.state.sessionmaker() as db:
        row = await db.get(Improvement, improvement_id)
        if row is None or row.status != "running":
            raise _Gone()
        version = await db.get(AgentVersion, row.base_version_id)
        if version is None:
            raise _Gone()
        project_id, owner_id, attempt = row.project_id, row.owner_id, row.attempt
        payer = payer_id or owner_id  # whose account the model calls are on
        tidying = row.trigger == "tidy"
        employee = version.build_id is None  # an AI employee: plan version + learned rules
        if employee:
            try:
                plan = await load_plan(db, project_id, version.prd_version or 0)
            except NotAnEmployee:
                raise _Gone() from None
            base, rules = system_prompt(plan), version.rules or ""
            tools = _employee_tools(app, plan)
            slots: dict[str, str] = {}
            number, base_build_id, prd_version = version.number, None, version.prd_version
        else:
            base_build = await db.get(Build, version.build_id)
            if base_build is None:
                raise _Gone()
            files = await images.package_files(db, base_build.id)
            base, rules = split_rules(files.get("prompt.md", ""))
            tools = await agents.tools_of(db, base_build)
            slots = {p: files[p] for p in SLOT_PATHS if p in files}
            number, base_build_id = version.number, base_build.id
            prd_version = base_build.prd_version
        previous = row.new_rules
        stored = _stored(app, row) if attempt > 1 else None
        returned: list[str] = []
        if attempt > 1 and row.feedback_ids:
            # A retry from review: the items the last attempt proposed are back in play, so the
            # improver sees their corrections and this attempt re-decides which it carries.
            returned = list(
                await db.scalars(
                    select(FeedbackItem.id).where(
                        FeedbackItem.id.in_([str(i) for i in row.feedback_ids]),
                        FeedbackItem.status == "proposed",
                    )
                )
            )
            await store.return_to_inbox(db, returned)
            row.feedback_ids = []
            await db.commit()
    await _write_back(app, returned)

    async def on_live(case_ids: list[str] | None = None) -> list[dict[str, Any]]:
        """The live version on the saved tests (an employee: replayed with its rules)."""
        if employee:
            return await run_saved(
                app, project_id, owner_id, None, case_ids, rules=rules, **payer_kw(payer_id)
            )
        return await run_saved(
            app, project_id, owner_id, base_build_id, case_ids, **payer_kw(payer_id)
        )

    # 1. The live version on the saved tests (a retry reuses the stored results).
    regressed_before: list[dict[str, Any]] = []
    if stored is not None:
        live = [
            {
                "caseId": r["caseId"],
                "input": r["input"],
                "passed": bool(r["live"]),
                "failures": list(r.get("failures") or []) if not r["live"] else [],
                "flaky": False,
                "pool": _pool(r.get("pool")),
                "score": r.get("liveScore"),
                "cost": r.get("liveCost"),
                "seconds": r.get("liveSeconds"),
            }
            for r in stored
        ]
        # The improver hears about Learn regressions only.
        regressed_before = [
            r for r in stored if r.get("regression") and _pool(r.get("pool")) == "learn"
        ]
        # A case saved since the stored run has no live result yet: run just those.
        async with app.state.sessionmaker() as db:
            saved_ids = [r.id for r in await saved.list_rows(db, project_id)]
        known = {e["caseId"] for e in live}
        missing = [cid for cid in saved_ids if cid not in known]
        if missing:
            await _update(app, improvement_id, stage=STAGE_LIVE.format(n=number))
            added = _live_entries(await on_live(missing))
            live += added
            await _update(
                app,
                improvement_id,
                results_ciphertext=seal(stored + _comparison(added, None), app.state.settings),
                live_passed=sum(1 for e in live if e["passed"]),
                live_total=len(live),
            )
    else:
        await _update(app, improvement_id, stage=STAGE_LIVE.format(n=number), old_rules=rules)
        live = _live_entries(await on_live())
        await _update(
            app,
            improvement_id,
            results_ciphertext=seal(_comparison(live, None), app.state.settings),
            live_passed=sum(1 for e in live if e["passed"]),
            live_total=len(live),
        )

    if tidying:  # removing a rule nobody needed: one remove operation, no improver
        proposal = await _tidy_proposal(app, project_id, rules)
    else:
        proposal = await _rules_proposal(
            app,
            improvement_id,
            payer,
            project_id,
            base=base,
            rules=rules,
            live=live,
            regressed_before=regressed_before,
            attempt=attempt,
            previous=previous,
            tools=tools,
        )
    await _update(
        app,
        improvement_id,
        new_rules=proposal.rules,
        sentence=proposal.sentence,
        stage=STAGE_CANDIDATE if employee else STAGE_BUILD,
    )
    await _measure(
        app,
        improvement_id,
        owner_id,
        project_id,
        payer_id=payer_id,
        employee=employee,
        base=base,
        rules=rules,
        slots=slots,
        prd_version=prd_version,
        base_build_id=base_build_id,
        live=live,
        proposal=proposal,
    )


async def _tidy_proposal(app: Any, project_id: str, rules: str) -> Proposal:
    """Removing the rule nobody needed (`autonomy.tidy`), still there in the live rules."""
    from zerolag.autonomy import tidy  # the loop imports this module

    async with app.state.sessionmaker() as db:
        item = await tidy.stale_item(db, project_id, datetime.now(UTC))
        await db.commit()
    ops = tidy.remove_op(rules, item) if item is not None else None
    if ops is None:
        raise _Fail(NOTHING_TO_TIDY)
    return Proposal(
        rules=join_items(apply_ops(rule_items(rules), ops)), sentence=tidy.TIDY_SENTENCE, ops=ops
    )


async def _rules_proposal(
    app: Any,
    improvement_id: str,
    owner_id: str,
    project_id: str,
    *,
    base: str,
    rules: str,
    live: list[dict[str, Any]],
    regressed_before: list[dict[str, Any]],
    attempt: int,
    previous: str | None,
    tools: list[str],
) -> Proposal:
    """Steps 2 and 3: the improver's new rules for the failing Learn cases."""
    # 2. Nothing fails: nothing to improve. Only failing Learn cases can be shown to the
    # improver: Hidden and Core failures never reach its prompt.
    if all(e["passed"] for e in live):
        raise _Fail(NOTHING_TO_IMPROVE)
    failing = [e for e in live if not e["passed"] and e["pool"] == "learn"]
    if not failing:
        raise _Fail(NOTHING_TO_LEARN)

    # 3. The improver writes new rules.
    await _update(app, improvement_id, stage=STAGE_RULES)
    asked = [e["caseId"] for e in failing] + [r["caseId"] for r in regressed_before]
    corrections = await _corrections(app, project_id, asked)
    return await propose(
        app,
        owner_id,
        project_id,
        base_prompt=base,
        rules=rules,
        failing=[
            FailingCase(
                input=e["input"],
                failures=shown_failures(e["failures"]),
                feedback=corrections.get(e["caseId"], []),
            )
            for e in failing
        ],
        regressed=[
            FailingCase(
                input=r["input"],
                failures=shown_failures(list(r.get("failures") or [])),
                feedback=corrections.get(r["caseId"], []),
            )
            for r in regressed_before
        ]
        if attempt > 1
        else None,
        previous=previous if attempt > 1 else None,
        tools=tools,
    )


APP_TOOLS = ("apps_list", "app_actions", "app_run", "app_propose")
NO_APPS = "(no apps: the app tools reach none)"


def _employee_tools(app: Any, plan: Any) -> list[str]:
    """What an AI employee can use, for the improver: its tools, and the apps its plan grants
    (the app tools reach only those; with none, they are left out and that is said)."""
    from zerolag.employees.replay import offered_tools  # it runs models, which import this

    apps = [f"{g.app} (app)" for g in plan.apps]
    names = [t.name for t in offered_tools(app) if apps or t.name not in APP_TOOLS]
    return names + (apps or [NO_APPS])


async def _measure(
    app: Any,
    improvement_id: str,
    owner_id: str,
    project_id: str,
    *,
    payer_id: str | None = None,
    employee: bool,
    base: str,
    rules: str,
    slots: dict[str, str],
    prd_version: int | None,
    base_build_id: str | None,
    live: list[dict[str, Any]],
    proposal: Proposal,
) -> None:
    """Steps 4 to 8: build and measure the candidate, gate it, and store the proposal.
    `payer_id`: the co-editor whose model calls these are (None: the owner's)."""
    payer = payer_id or owner_id

    async def on_live(case_ids: list[str] | None = None) -> list[dict[str, Any]]:
        if employee:
            return await run_saved(
                app, project_id, owner_id, None, case_ids, rules=rules, **payer_kw(payer_id)
            )
        return await run_saved(
            app, project_id, owner_id, base_build_id, case_ids, **payer_kw(payer_id)
        )

    # 4. The hidden candidate: the base build's slots with the new rules. It renders on the
    # latest template, so the base build must still be on it (the template may have moved).
    # An employee has no build: its candidate is the same plan replayed with the new rules.
    cand_build_id: str | None = None
    if not employee:
        async with app.state.sessionmaker() as db:
            built_on = await db.get(Build, base_build_id)
            current = built_on is not None and await on_latest_template(db, built_on)
        if not current:
            raise _Fail(TEMPLATE_FIRST_MESSAGE)
        assert prd_version is not None
        cand = await build_candidate(
            app,
            project_id,
            prd_version,
            {**slots, "prompt.md": join_rules(base, proposal.rules)},
        )
        await _update(app, improvement_id, candidate_build_id=cand.id)
        if cand.status != "ready":
            raise _Fail(
                f"The candidate didn't build: {cand.error}"
                if cand.error
                else "The candidate didn't build."
            )
        cand_build_id = cand.id
        await _update(app, improvement_id, stage=STAGE_CANDIDATE)

    async def on_candidate(case_ids: list[str] | None = None) -> list[dict[str, Any]]:
        if employee:
            return await run_saved(
                app,
                project_id,
                owner_id,
                None,
                case_ids,
                rules=proposal.rules,
                **payer_kw(payer_id),
            )
        return await run_saved(
            app, project_id, owner_id, cand_build_id, case_ids, **payer_kw(payer_id)
        )

    # 5. The candidate on the saved tests.
    candidate = {
        r["caseId"]: {**r, "regression": False} for r in _live_entries(await on_candidate())
    }
    live = [e for e in live if e["caseId"] in candidate]  # a case removed meanwhile drops out

    # Core cases run CORE_RUNS times in all on the candidate; each must pass every time.
    core_ids = [e["caseId"] for e in live if e["pool"] == "core"]
    if core_ids:
        core_runs = {cid: [candidate[cid]] for cid in core_ids}
        for _ in range(CORE_RUNS - 1):
            for r in _live_entries(await on_candidate(core_ids)):
                if r["caseId"] in core_runs:
                    core_runs[r["caseId"]].append(r)
        for cid, of_case in core_runs.items():
            clean, failures = _core_verdict(of_case)
            candidate[cid] = {
                **candidate[cid],
                "passed": all(clean),
                "failures": [] if all(clean) else failures,
                "coreRuns": clean,
            }

    # 6. A case the candidate seems to break runs once more on both builds; it is a regression
    # only when the re-run agrees. Otherwise the candidate's re-run result stands. A core case
    # is decided by its runs above, by the gate's `core` rule: never a regression.
    differ = [
        e["caseId"]
        for e in live
        if e["pool"] != "core" and e["passed"] and not candidate[e["caseId"]]["passed"]
    ]
    if differ:
        await _update(app, improvement_id, stage=STAGE_RECHECK)
        live_again = {r["caseId"]: r for r in _live_entries(await on_live(differ))}
        cand_again = {r["caseId"]: r for r in _live_entries(await on_candidate(differ))}
        for cid in differ:
            again = cand_again.get(cid)
            if again is None:
                continue
            still_live = bool(live_again.get(cid, {}).get("passed"))
            candidate[cid] = {**again, "regression": still_live and not again["passed"]}

    # 7. The release gate: quality re-scored where the candidate seems worse, anchors, reach.
    await _update(app, improvement_id, stage=STAGE_GATE)
    async with app.state.sessionmaker() as db:
        job = await runs._job(db, project_id)
        anchors = await load_anchors(db, app.state.settings, project_id)
    await _rescore(app, payer, project_id, job, live, candidate)
    agreement = await anchor_agreement(app, payer, project_id, job, anchors)
    results = _comparison(live, candidate)
    verdict = evaluate_gate(
        GateInputs(
            entries=results,
            ops=proposal.ops,
            rules_chars=len(proposal.rules),
            anchors=agreement,
            same_reach=employee or await _same_reach(app, base_build_id, cand_build_id),
            rule_problem=None,  # the improver's clean-rules screen already dropped any
        )
    )

    # 8. The proposal, for review.
    fixed = [r["caseId"] for r in results if not r["live"] and r["candidate"]]
    async with app.state.sessionmaker() as db:
        row = await db.get(Improvement, improvement_id)
        if row is None or row.status != "running":
            raise _Gone()
        linked = await store.linked_feedback(db, project_id, fixed)
        item_ids = [item.id for cid in fixed for item in linked[cid]]
        await store.mark_proposed(db, item_ids, await store.next_version_number(db, project_id))
        row.results_ciphertext = seal(results, app.state.settings)
        row.live_passed = sum(1 for r in results if r["live"])
        row.live_total = len(results)
        row.candidate_passed = sum(1 for r in results if r["candidate"])
        row.candidate_total = len(results)
        row.regressions = sum(
            1 for r in results if r["regression"] and r["pool"] in ("learn", "hidden")
        )
        row.gate_passed, row.gate_rule = verdict.passed, verdict.failed_rule
        row.scorecard_ciphertext = seal(verdict.scorecard, app.state.settings)
        row.feedback_ids = item_ids
        row.status, row.stage, row.error = "review", None, None
        row.finished_at = datetime.now(UTC)
        _deciding_ids.add(improvement_id)  # the loop leaves it alone: it is decided here
        try:
            await db.commit()
        except BaseException:
            _deciding_ids.discard(improvement_id)
            raise
    _decide_later(app, improvement_id)
    await _write_back(app, item_ids)  # callers see the new status now, or after the next sync


def _decide_later(app: Any, improvement_id: str) -> None:
    """Decide the proposal in a task of its own, outside this run: the owner's revert or
    rebuild cancels a running improvement (`store.close_stale`), never the decision, which
    the release's own lock and checks settle."""
    _deciding_ids.add(improvement_id)
    task = asyncio.create_task(_decide(app, improvement_id))
    _deciding.add(task)
    task.add_done_callback(_deciding.discard)
    task.add_done_callback(lambda _t: _deciding_ids.discard(improvement_id))


def deciding(improvement_id: str) -> bool:
    """Whether this process is deciding the proposal now (or about to)."""
    return improvement_id in _deciding_ids


async def _decide(app: Any, improvement_id: str) -> None:
    """The agent's own proposal: released at Automatic, else the owner hears it waits
    (`autonomy.decide`). The proposal stays in review whatever happens here."""
    from zerolag.autonomy import decide  # it releases, which imports the runtime

    try:
        await decide.after_review(app, improvement_id)
    except Exception:
        log.exception("improvement %s couldn't be decided", improvement_id)


def _measured(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


async def _rubrics(app: Any, project_id: str, case_ids: list[str]) -> dict[str, str | None]:
    """Each case's criteria as its scorer saw them (`owner_criteria`; None when it has none)."""
    wanted = set(case_ids)
    out: dict[str, str | None] = {}
    async with app.state.sessionmaker() as db:
        for r in await saved.list_rows(db, project_id):
            if r.id not in wanted:
                continue
            checks = saved.open_case(r, app.state.settings).get("checks") or []
            out[r.id] = owner_criteria(checks if isinstance(checks, list) else [])
    return out


async def _rescore(
    app: Any,
    owner_id: str,
    project_id: str,
    job: str,
    live: list[dict[str, Any]],
    candidate: dict[str, dict[str, Any]],
) -> None:
    """A case the candidate scores lower on is scored once more on both replies; the second
    pair stands when both scores come back (a reply not kept, from an earlier attempt, can't
    be re-scored)."""
    lower = [
        e
        for e in live
        if (c := candidate.get(e["caseId"])) is not None
        and _measured(e.get("score"))
        and _measured(c.get("score"))
        and c["score"] < e["score"]
        and e.get("output")
        and c.get("output")
    ]
    if not lower:
        return
    rubrics = await _rubrics(app, project_id, [e["caseId"] for e in lower])
    for e in lower:
        c = candidate[e["caseId"]]
        rubric = rubrics.get(e["caseId"])
        again = [
            await score_reply(app, owner_id, job, e["input"], out, rubric, project_id=project_id)
            for out in (e["output"], c["output"])
        ]
        if None not in again:
            e["score"], c["score"] = again


def _reach_view(files: dict[str, str]) -> Any:
    """What a build can reach, for comparing a candidate with its base: agent.yaml parsed with
    each tool reduced to its name (a tool's description and schema are Zerolag's registry text
    at render time, not the improver's doing), every non-prompt slot, and the prompt without its
    learned rules. Tool order doesn't count. None when agent.yaml can't be read."""
    try:
        agent = yaml.safe_load(files.get("agent.yaml") or "")
    except yaml.YAMLError:
        return None
    if not isinstance(agent, dict):
        return None
    tools = agent.get("tools") or []
    if isinstance(tools, list):  # the same tools in another order are the same reach
        tools = sorted((t.get("name") if isinstance(t, dict) else t for t in tools), key=repr)
    agent = {**agent, "tools": tools}
    slots = {p: files.get(p) for p in SLOT_PATHS if p != "prompt.md"}
    return agent, slots, split_rules(files.get("prompt.md", ""))[0]


async def _same_reach(app: Any, base_build_id: str | None, cand_build_id: str | None) -> bool:
    """The candidate changes only the learned rules: the same agent.yaml (tools by name), the
    same non-prompt slots, and a prompt that differs only in the rules section."""
    if base_build_id is None or cand_build_id is None:
        return False
    async with app.state.sessionmaker() as db:
        base = _reach_view(await images.package_files(db, base_build_id))
        cand = _reach_view(await images.package_files(db, cand_build_id))
    return base is not None and base == cand


async def _write_back(app: Any, item_ids: list[str]) -> None:
    for item_id in item_ids:
        try:
            await feedback_store.write_back(app, item_id)
        except Exception:
            log.warning("couldn't write a feedback status back to an agent", exc_info=True)
