"""Drive the real builder through its HTTP API for one eval case."""

import asyncio
import contextlib
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from zerolag.builder import turns as builder_turns
from zerolag.builder.loop import ERROR_MESSAGE, GAVE_UP_MESSAGE
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.connections.models import Connection
from zerolag.evals.cases import EvalCase, SeedAgent, SeedSkill
from zerolag.evals.scoring import Outcome
from zerolag.generate.models import Build
from zerolag.outside import tokens
from zerolag.proxy.limits import is_limit_refusal
from zerolag.proxy.metering import UsageEvent
from zerolag.runtime.models import AgentRuntime
from zerolag.skills import library
from zerolag.skills.format import ParsedSkill

DECLINE_MARKER = "I can't build that yet."
# The builder's fixed failure sentences: the cap one carries the amount, so match its start.
_FAILURES = (GAVE_UP_MESSAGE, ERROR_MESSAGE)
DEV_DATABASE = "zerolag"
PASSWORD = "correct horse battery"
BUILD_POLL_S = 2
BUILD_POLLS = 90  # up to 180 s
TOKEN_NAME = "Claude Code"  # the eval's personal token, as the Studio shows its turns
TURN_POLL_S = 2  # well inside the token's 60 calls a minute
TURN_POLLS = 150  # up to 300 s


def open_question(project: dict) -> dict | None:
    """The newest question the person hasn't answered yet."""
    return next(
        (
            m["question"]
            for m in reversed(project["messages"])
            if m.get("question") and "answer" not in m["question"]
        ),
        None,
    )


def last_assistant_text(project: dict) -> str:
    """All assistant text after the person's last message: the reply may be split across
    several messages (an explanation, then the list of what Zerolag can build)."""
    parts: list[str] = []
    for m in reversed(project["messages"]):
        if m["role"] == "user":
            break
        parts.append(m.get("text") or (m.get("question") or {}).get("text") or "")
    return " ".join(reversed(parts))


def classify(project: dict) -> Literal["plan", "decline", "stuck"]:
    if project["status"] == "prd":
        return "plan"
    if last_assistant_text(project).startswith(DECLINE_MARKER):
        return "decline"
    if open_question(project) is None:
        return "stuck"
    raise ValueError("still asking")


def next_reply(case: EvalCase, question: dict, used: int) -> str:
    if used < len(case.answers):
        return case.answers[used]
    return question["options"][0]["label"]


EVAL_DATABASE_PREFIX = "zerolag_eval"


def check_eval_url(url: str) -> None:
    """Allow only databases named `zerolag_eval…`: the eval run wipes the one it's given, and a
    URL with no database name would otherwise connect to the dev one."""
    name = make_url(url).database or ""
    if name == DEV_DATABASE or not name.startswith(EVAL_DATABASE_PREFIX):
        raise ValueError(
            "refusing to run evals on the dev database: "
            f"the eval database's name must start with {EVAL_DATABASE_PREFIX}"
        )


def builder_failure(project: dict) -> str | None:
    """The builder's own failure sentence (gave up, error, daily cap), if that's its last text."""
    last = last_assistant_text(project).strip()
    if last in _FAILURES or is_limit_refusal(last):
        return last
    return None


def settle(project: dict) -> tuple[Literal["plan", "decline", "stuck", "error"], str | None]:
    """The outcome kind once the conversation stops, and the builder's failure sentence."""
    if project["status"] != "prd" and (failure := builder_failure(project)):
        return "error", failure
    if _asking(project):
        return "stuck", None  # still asking when the turn cap was hit
    return classify(project), None


def _asking(project: dict) -> bool:
    try:
        classify(project)
    except ValueError:
        return True
    return False


def _ok(r: httpx.Response) -> dict[str, Any]:
    if r.status_code >= 400:
        raise RuntimeError(f"{r.request.method} {r.request.url.path} gave {r.status_code}")
    return r.json()


async def _cost(app: FastAPI, user_id: str | None) -> Decimal:
    if user_id is None:
        return Decimal(0)
    async with app.state.sessionmaker() as s:
        total = await s.scalar(
            select(func.coalesce(func.sum(UsageEvent.cost_usd), 0)).where(
                UsageEvent.owner_id == user_id
            )
        )
    return Decimal(total)


async def _connect(app: FastAPI, user_id: str, apps: list[str]) -> None:
    """Active connection rows for the case's apps: what list_connections reports. Nothing
    calls the app during a plan-only eval."""
    if not apps:
        return
    async with app.state.sessionmaker() as s:
        for name in apps:
            s.add(Connection(owner_id=user_id, provider="composio", app=name, status="active"))
        await s.commit()


async def _seed_skills(app: FastAPI, user_id: str, skills: list[SeedSkill]) -> None:
    """The case's skills in the eval user's library, what list_skills reports."""
    if not skills:
        return
    async with app.state.sessionmaker() as s:
        for sk in skills:
            parsed = ParsedSkill(name=sk.name, description=sk.description, body="Eval skill.")
            await library.save(s, user_id, parsed, source="yours")
        await s.commit()


async def _seed_agents(app: FastAPI, user_id: str, agents: list[SeedAgent]) -> dict[str, str]:
    """The case's existing agents: a project with a plan, a ready build and (by default) a
    running deployment, which is what list_agents reports. Nothing calls them during a
    plan-only eval. Returns their names by id."""
    names: dict[str, str] = {}
    if not agents:
        return names
    async with app.state.sessionmaker() as s:
        for a in agents:
            project = Project(owner_id=user_id, title=a.name, prompt=a.job, status="ready")
            s.add(project)
            await s.flush()
            plan = {"template": a.template, "name": a.name, "job": a.job}
            s.add(PrdVersion(project_id=project.id, owner_id=user_id, version=1, data=plan))
            s.add(Build(project_id=project.id, owner_id=user_id, prd_version=1, status="ready"))
            status = "running" if a.deployed else "none"
            s.add(AgentRuntime(project_id=project.id, owner_id=user_id, deployed_status=status))
            names[project.id] = a.name
        await s.commit()
    return names


async def _token_headers(app: FastAPI, user_id: str) -> dict[str, str]:
    """A `build` token of the eval user's, reaching only the agents it starts."""
    async with app.state.sessionmaker() as s:
        _token, plaintext = await tokens.create(
            s,
            user_id,
            name=TOKEN_NAME,
            permissions=["build"],
            all_agents=False,
            project_ids=[],
            daily_cap_usd=Decimal("5.00"),
            confirm_risky=True,
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
        await s.commit()
    return {"authorization": f"Bearer {plaintext}"}


async def _turn_ended(c: httpx.AsyncClient, h: dict[str, str], pid: str, turn_id: str) -> None:
    """Polls a token's builder turn until it has ended (done or failed)."""
    for _ in range(TURN_POLLS):
        turn = _ok(await c.get(f"/v1/agents/{pid}/turns/{turn_id}", headers=h))
        if turn["status"] not in builder_turns.OPEN:
            return
        await asyncio.sleep(TURN_POLL_S)
    raise RuntimeError("the token's builder turn never ended")


async def _project_after(c: httpx.AsyncClient, pid: str) -> dict[str, Any]:
    """The project as the Studio reads it, once its token turn ended. Raises when the
    person's first message isn't marked as the token's, so the case proves the token path."""
    project = _ok(await c.get(f"/api/projects/{pid}"))
    first = next((m for m in project["messages"] if m.get("role") == "user"), {})
    if first.get("via") != builder_turns.VIA.format(name=TOKEN_NAME):
        raise RuntimeError("the turn wasn't the token's")
    return project


async def _converse_by_token(
    app: FastAPI, c: httpx.AsyncClient, user_id: str, case: EvalCase
) -> tuple[dict[str, Any], int]:
    """The conversation over `/v1`, as someone's own AI tool holds it: start the agent from
    the case's prompt, answer each question with a message, waiting on every turn."""
    h = await _token_headers(app, user_id)
    started = _ok(await c.post("/v1/agents", json={"message": case.prompt}, headers=h))
    pid = started["agent"]["id"]
    await _turn_ended(c, h, pid, started["turn"]["id"])
    project = await _project_after(c, pid)
    turns, used = 1, 0
    while _asking(project) and turns <= case.expect.max_turns:
        question = open_question(project)
        assert question is not None
        reply = next_reply(case, question, used)
        used += 1
        turn = _ok(await c.post(f"/v1/agents/{pid}/messages", json={"message": reply}, headers=h))
        await _turn_ended(c, h, pid, turn["id"])
        project = await _project_after(c, pid)
        turns += 1
    return project, turns


async def run_case(app: FastAPI, case: EvalCase, build: bool) -> Outcome:
    """One fresh user, one project; never raises (a failure is an `error` outcome)."""
    user_id: str | None = None
    turns = 0
    project: dict[str, Any] | None = None
    build_status: str | None = None
    agent_names: dict[str, str] = {}
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://eval", timeout=300
        ) as c:
            email = f"eval-{case.id}-{secrets.token_hex(3)}@example.invalid"
            r = await c.post("/api/auth/signup", json={"email": email, "password": PASSWORD})
            user_id = _ok(r)["id"]
            await _connect(app, user_id, case.connections)
            await _seed_skills(app, user_id, case.skills)
            agent_names = await _seed_agents(app, user_id, case.agents)

            if case.via_token:
                project, turns = await _converse_by_token(app, c, user_id, case)
            else:
                project = _ok(await c.post("/api/projects", json={"prompt": case.prompt}))
                turns = 1
                used = 0
                while _asking(project) and turns <= case.expect.max_turns:
                    question = open_question(project)
                    assert question is not None
                    reply = next_reply(case, question, used)
                    used += 1
                    project = _ok(
                        await c.post(
                            f"/api/projects/{project['id']}/messages", json={"text": reply}
                        )
                    )
                    turns += 1
            kind, failure = settle(project)

            if build and case.build and kind == "plan":
                _ok(await c.post(f"/api/projects/{project['id']}/approve", json={}))
                # The build is a background task on this event loop: keep polling it.
                for _ in range(BUILD_POLLS):
                    await asyncio.sleep(BUILD_POLL_S)
                    build_status = _ok(await c.get(f"/api/projects/{project['id']}/build"))[
                        "status"
                    ]
                    if build_status != "building":
                        break

        prd = PrdView.model_validate(project["prd"]) if kind == "plan" else None
        return Outcome(
            kind=kind,
            prd=prd,
            turns=turns,
            cost_usd=await _cost(app, user_id),
            last_text=last_assistant_text(project),
            error=failure,
            build_status=build_status,
            agent_names=agent_names,
        )
    except Exception as exc:  # noqa: BLE001 - one broken case must not stop the run
        cost = Decimal(0)
        with contextlib.suppress(Exception):
            cost = await _cost(app, user_id)
        return Outcome(
            kind="error",
            prd=None,
            turns=turns,
            cost_usd=cost,
            last_text=last_assistant_text(project) if project else "",
            error=type(exc).__name__ + ": " + str(exc)[:200],
            build_status=build_status,
        )
