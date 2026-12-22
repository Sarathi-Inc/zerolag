"""Replaying an AI employee's test cases: its prompt (with the given learned rules) and its
tools' schemas against a model, in-process, with every tool call faked.

Nothing real ever runs here. No tool's `run` and no tool gateway call is ever made: the
model's tool calls are answered from this module alone. `share_plan` and `progress` get their
acknowledgement, `final_answer` ends the case, and every other name, including tools added
after this was written and names the model made up, gets a recorded result or `STAND_IN`.
Every recorded or stand-in result reaches the model as untrusted data (`jobs.wrap_untrusted`),
whatever its name, even one of Zerolag's own tools; only the two acknowledgements above use
`brain.wrap_result`.

Model turns go through the model gateway under one `preview` token per run, metered to the
owner like a Test run."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from zerolag.assistant import runtime as jobs
from zerolag.assistant import tools as brain
from zerolag.employees import spec
from zerolag.employees.cases import EmployeeCase
from zerolag.employees.plan import EmployeePlan
from zerolag.employees.prompt import system_prompt
from zerolag.generate.cases import Judge, evaluate, owner_criteria
from zerolag.generate.runner import CapReached, ScoreFn, _cap_message, _revoke_shielded
from zerolag.handoffs import members
from zerolag.handoffs import tools as handoff_tools
from zerolag.proxy.limits import is_limit_refusal
from zerolag.proxy.tokens import issue_token
from zerolag.versions.judge import judge_check

STAND_IN = {
    "testRun": True,
    "note": "This is a test run, so nothing was done and no real data was read for this call.",
}
MAX_TURNS = 12  # model turns per case
CASE_TIMEOUT_S = 180
TOKEN_NAME = "AI employee test run"
TOO_MANY_TURNS = f"The AI employee didn't finish within {MAX_TURNS} steps."
TOO_SLOW = "The AI employee didn't finish in time."

# (app, token plaintext) -> the model call. A seam: tests swap in a scripted model.
model_caller: Callable[[Any, str], jobs.ModelCall] = jobs.gateway_model_caller

# (rubric, case input, output) -> a failure sentence, or None when the reply meets the rubric.
# `replay_cases` binds `versions.judge.judge_check` to the owner and the employee.
JudgeFn = Callable[[str, str, str], Awaitable[str | None]]


@dataclass
class ReplayResult:
    index: int
    passed: bool
    failures: list[str] = field(default_factory=list)
    output: str = ""
    tools_called: list[str] = field(default_factory=list)
    input: str = ""  # the case's input text
    # Measured (Level 8): the 1-5 quality score (only when a scorer ran), the model turns'
    # cost and the case's time.
    score: int | None = None
    cost_usd: float | None = None
    seconds: float | None = None

    def to_dict(self) -> dict[str, Any]:
        """The keys a built agent's `CaseResult` gives (improve and the Studio read either
        alike; a replay is never flaky nor waits for documents), plus its output and tools."""
        return {
            "index": self.index,
            "input": self.input,
            "passed": self.passed,
            "flaky": False,
            "failures": list(self.failures),
            "needs_documents": False,
            "score": self.score,
            "cost_usd": self.cost_usd,
            "seconds": self.seconds,
            "output": self.output,
            "toolsCalled": list(self.tools_called),
        }


def offered_tools(app: Any) -> list[jobs.JobTool]:
    """The tools an employee job offers (memory's left out), as in `spec.build`. Only their
    schemas are used here."""
    tools = [t for t in brain.base_tools(app) if t.name not in spec.NOT_OFFERED]
    names = {t.name for t in tools}
    return tools + [t for name, t in spec._EXTRA.items() if name not in names]


async def ask_offers(app: Any, owner_id: str, project_id: str) -> list[tuple[str, members.Member]]:
    """The employee's Can ask list as its ask tools' names (Level 9: a team lead), ready or
    not, so a test never depends on what is deployed. Named as a real job names them."""
    async with app.state.sessionmaker() as db:
        found = await members.members_for(db, owner_id, project_id)
    if not found:
        return []
    names = handoff_tools.tool_names(found, [t.name for t in offered_tools(app)])
    return list(zip(names, found, strict=True))


def _ask_schemas(asks: list[tuple[str, members.Member]]) -> list[dict]:
    return [
        {
            "name": name,
            "description": handoff_tools.describe(m),
            "input_schema": handoff_tools.SCHEMA,
        }
        for name, m in asks
    ]


def _schemas(tools: list[jobs.JobTool]) -> list[dict]:
    return [
        {"name": t.name, "description": t.description, "input_schema": t.input_schema}
        for t in tools
    ]


def _acknowledge(name: str, data: dict) -> dict:
    """`share_plan`'s and `progress`'s results, without posting anything to a chat."""
    if name == brain.SHARE_PLAN:
        steps = data.get("steps")
        if not isinstance(steps, list) or not all(isinstance(s, str) and s.strip() for s in steps):
            return {"ok": False, "error": brain.BAD_PLAN}
        numbered = [{"step": i, "text": " ".join(s.split())} for i, s in enumerate(steps, 1)]
        return {"ok": True, "steps": numbered, "message": brain.PLAN_SHARED}
    return {"ok": True, "step": data.get("step"), "message": brain.PROGRESS_SHOWN}


class _Recordings:
    """A case's recorded results, each given out once: equal input first, then same tool."""

    def __init__(self, recorded: list[dict]):
        self.left = list(recorded)

    def take(self, name: str, data: dict) -> dict:
        same = [r for r in self.left if r["tool"] == name]
        pick = next((r for r in same if r["input"] == data), same[0] if same else None)
        if pick is None:
            return dict(STAND_IN)
        self.left.remove(pick)
        return pick["result"]


async def _loop(
    app: Any,
    plan: EmployeePlan,
    rules: str,
    case: EmployeeCase,
    call: jobs.ModelCall,
    called: list[str],
    asks: list[tuple[str, members.Member]] | None = None,
) -> tuple[str, str | None]:
    """(output, failure sentence or None). Appends each tool the model called to `called`.
    `asks`: a lead's ask tools; their calls are answered like any other tool's (recorded or
    the stand-in, always untrusted)."""
    asks = asks or []
    system = system_prompt(
        plan,
        routine_name=case.routine,
        rules=rules,
        members=handoff_tools.prompt_section(asks),
    )
    tools = _schemas(offered_tools(app)) + _ask_schemas(asks)
    model = app.state.settings.assistant_model
    messages: list[dict] = [m.model_dump(mode="json") for m in case.history]
    messages.append({"role": "user", "content": case.input})
    recordings = _Recordings([r.model_dump(mode="json") for r in case.recorded])
    for _ in range(MAX_TURNS):
        reply = await call(model, system, messages, tools, 4096)
        uses = [b for b in reply.content if b.get("type") == "tool_use"]
        if not uses:
            text = "".join(b.get("text", "") for b in reply.content if b.get("type") == "text")
            return text.strip(), None
        messages.append({"role": "assistant", "content": reply.content})
        results = []
        for use in uses:
            name = str(use.get("name", ""))
            data = use.get("input") if isinstance(use.get("input"), dict) else {}
            if name == brain.FINAL_ANSWER:
                text = data.get("text")
                return (text.strip() if isinstance(text, str) else "") or "Done.", None
            if name in (brain.SHARE_PLAN, brain.PROGRESS):
                content = brain.wrap_result(name, _acknowledge(name, data))
            else:  # any other name, known or not: never run, always faked, always untrusted
                called.append(name)
                content = jobs.wrap_untrusted(name, recordings.take(name, data))
            results.append(
                {"type": "tool_result", "tool_use_id": str(use.get("id", "")), "content": content}
            )
        messages.append({"role": "user", "content": results})
    return "", TOO_MANY_TURNS


async def replay_case(
    app: Any,
    owner_id: str,
    project_id: str,
    plan: EmployeePlan,
    rules: str,
    case: dict,
    index: int,
    call: jobs.ModelCall,
    judge: JudgeFn,
    scorer: ScoreFn | None = None,
) -> ReplayResult:
    """Replay one case (a dict from `validate_employee_case`) and check its answer. `judge`
    grades the `judge` checks; `scorer`, when given, scores the answer 1-5. The result carries
    the model turns' cost and the case's time. A model error is the case's failure;
    `CapReached` (from `call`, `judge` or `scorer`) propagates."""
    parsed = EmployeeCase.model_validate(case)
    called: list[str] = []
    spent: list[float] = []

    async def metered(*args: Any, **kwargs: Any) -> jobs.ModelReply:
        reply = await call(*args, **kwargs)
        spent.append(float(reply.cost_usd))
        return reply

    started = time.monotonic()
    asks = await ask_offers(app, owner_id, project_id)
    try:
        output, failure = await asyncio.wait_for(
            _loop(app, plan, rules, parsed, metered, called, asks), CASE_TIMEOUT_S
        )
    except TimeoutError:
        output, failure = "", TOO_SLOW
    except jobs.ModelError as e:
        output, failure = "", e.sentence
    seconds = time.monotonic() - started
    if failure is not None:
        failures = [failure]
    else:
        trace = [{"name": n, "called": True} for n in called]
        failures = evaluate(parsed, output, trace)  # type: ignore[arg-type]  # reads .checks only
        for check in parsed.checks:
            if isinstance(check, Judge) and (
                verdict := await judge(check.rubric, parsed.input, output)
            ):
                failures.append(verdict)
    result = ReplayResult(index, not failures, failures, output, called, parsed.input)
    result.cost_usd, result.seconds = sum(spent), seconds
    if scorer is not None and output:
        result.score = await scorer(parsed.input, output, owner_criteria(parsed.checks))
    return result


def _capped(app: Any, owner_id: str, call: jobs.ModelCall) -> jobs.ModelCall:
    """`call`, raising `CapReached` when the owner's daily cap refused it (as `judge_check`)."""

    async def capped(*args: Any, **kwargs: Any) -> jobs.ModelReply:
        try:
            return await call(*args, **kwargs)
        except jobs.ModelError as e:
            if is_limit_refusal(e.sentence):
                raise CapReached(e.sentence) from None
            if (message := await _cap_message(app, owner_id)) is not None:
                raise CapReached(message) from None
            raise

    return capped


async def replay_cases(
    app: Any,
    owner_id: str,
    project_id: str,
    plan: EmployeePlan,
    rules: str,
    cases: list[dict],
    lifetime: timedelta,
    scorer: ScoreFn | None = None,
    actor_user_id: str | None = None,
    payer_id: str | None = None,
) -> list[ReplayResult]:
    """Replay `cases` one at a time under one `preview` token that lives `lifetime`, revoked
    at the end, scoring each answer when a `scorer` is given. Raises `CapReached` when the
    daily cap refuses a call. `actor_user_id`: the collaborator who started the run (its
    spend counts toward the agent's helper allowance); `payer_id`: the co-editor who did (its
    tokens are theirs, on their caps; the agent's Can ask list stays the owner's)."""
    payer = payer_id or owner_id
    async with app.state.sessionmaker() as s:
        plaintext, token = await issue_token(
            s,
            payer,
            "preview",
            TOKEN_NAME,
            agent_id=project_id,
            tools=[],  # it may call no tool: a replay never runs one
            long_running=True,
            expires_at=datetime.now(UTC) + lifetime,
            actor_user_id=actor_user_id,
        )
        await s.commit()
        token_id = token.id

    async def judge(rubric: str, case_input: str, output: str) -> str | None:
        return await judge_check(
            app,
            payer,
            rubric,
            case_input,
            output,
            project_id=project_id,
            actor_user_id=actor_user_id,
        )

    try:
        call = _capped(app, payer, model_caller(app, plaintext))
        return [
            await replay_case(app, owner_id, project_id, plan, rules, case, i, call, judge, scorer)
            for i, case in enumerate(cases)
        ]
    finally:
        await _revoke_shielded(app, token_id)
