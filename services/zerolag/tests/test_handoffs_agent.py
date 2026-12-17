"""Level 9 plan 1, Task 5: a hand-off to a deployed chat or io agent is one POST /v1/runs to
its container, with the key read back from the container (as Activity does)."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from test_handoffs_members import _agent, _user

from zerolag.assistant import runtime as jobs
from zerolag.assistant.identity import ensure_identity
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.config import Settings
from zerolag.handoffs import chain, members, to_agent
from zerolag.handoffs.models import Handoff
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import issue_token
from zerolag.runtime import activity
from zerolag.runtime.models import AgentRuntime

KEY = "zl_agent_key_7f3a9c"
MODEL_KEY = "zlm_model_token_12ab"
CONTAINER = "zl-deployed-writer"
REQUEST = "Draft a short follow-up email to Acme about the renewal."
OK = {
    "run_id": "run_1",
    "status": "succeeded",
    "output": "Hi Acme, a quick note about your renewal.",
    "error": None,
    "conversation_id": "conv_1",
    "tool_calls": [],
}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


class FakeTarget:
    async def url(self, name: str) -> str:
        return f"http://{name}:8000"


@pytest.fixture
def agent_calls(app, monkeypatch):
    """The deployed agent: `calls` holds each request; `reply` answers them."""
    state: dict = {"calls": [], "reply": lambda req: httpx.Response(200, json=OK)}

    async def handler(request: httpx.Request) -> httpx.Response:
        state["calls"].append(request)
        reply = state["reply"]
        out = reply(request)
        return await out if hasattr(out, "__await__") else out

    app.state.target = FakeTarget()  # the app is the test's own
    app.state.agent_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def deployed(app_, project_id):
        return activity._Source("deployed", CONTAINER, KEY, [KEY, MODEL_KEY, ""])

    monkeypatch.setattr(activity, "deployed_source", deployed)
    return state


async def _setup(app, deployed: str = "running"):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        writer = await _agent(db, owner, "chat", deployed, "Writer")
        delegate = (await ensure_identity(db, owner.id)).agent_id
        thread = AssistantThread(owner_id=owner.id)
        db.add(thread)
        await db.flush()
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=owner.id,
            agent_id=delegate,
            kind="assistant",
            model="m",
            max_steps=10,
            max_usd=Decimal(1),
            max_seconds=600,
            input_json="x",
        )
        db.add(job)
        await db.commit()
        pos = await chain.position_of(db, job)
        member = next(m for m in await members.members_for(db, owner.id, None))
        assert member.project_id == writer
    ctx = jobs.JobContext(app, job.id, owner.id, thread.id, delegate, "assistant", False)
    return ctx, pos, member


async def _row(app, handoff_id: str) -> Handoff:
    async with app.state.sessionmaker() as db:
        row = await db.get(Handoff, handoff_id)
    assert row is not None
    return row


async def test_calls_runs_with_container_key(app, agent_calls):
    ctx, pos, member = await _setup(app)
    out = await to_agent.call(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    assert out.wait is None and out.final is None
    hid = out.result["handoff_id"]
    assert out.result == {
        "ok": True,
        "handoff_id": hid,
        "from": "Writer name",
        "answer": "Hi Acme, a quick note about your renewal.",
    }
    (request,) = agent_calls["calls"]
    assert request.method == "POST" and str(request.url) == f"http://{CONTAINER}:8000/v1/runs"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content) == {"input": REQUEST}  # no conversation_id
    row = await _row(app, hid)
    assert row.callee_kind == "agent" and row.status == "done" and row.depth == 1
    assert row.thread_id is None and row.job_id is None
    assert row.started_at is not None and row.ended_at is not None
    assert row.chain == [*pos.chain, member.project_id]
    settings = app.state.settings
    assert jobs.unseal(row.result_json, settings) == {"text": OK["output"], "run_id": OK["run_id"]}
    assert jobs.unseal(row.input_json, settings) == {"request": REQUEST}


async def test_send_back_appends_earlier_answer_and_fix(app, agent_calls):
    ctx, pos, member = await _setup(app)
    first = await to_agent.call(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    earlier = await _row(app, first.result["handoff_id"])
    again = await to_agent.call(
        ctx, pos, member, REQUEST, send_back_of=earlier, what_to_fix="Mention the 10% discount."
    )
    assert again.result["ok"] is True
    sent = json.loads(agent_calls["calls"][-1].content)
    assert set(sent) == {"input"}
    assert sent["input"].startswith(REQUEST)
    assert OK["output"] in sent["input"] and "Mention the 10% discount." in sent["input"]
    row = await _row(app, again.result["handoff_id"])
    assert row.send_back_of == earlier.id


async def test_not_deployed_is_not_ready(app, agent_calls, monkeypatch):
    async def none(app_, project_id):
        return None

    monkeypatch.setattr(activity, "deployed_source", none)
    ctx, pos, member = await _setup(app)
    out = await to_agent.call(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    hid = out.result["handoff_id"]
    assert out.result == {
        "ok": False,
        "handoff_id": hid,
        "error": "Writer name isn't ready: it's paused, turned off or not deployed.",
    }
    assert agent_calls["calls"] == []
    assert (await _row(app, hid)).status == "failed"


def _raise(exc: Exception):
    def reply(request):
        raise exc

    return reply


NO_ANSWER = "it didn't answer"
UNREADABLE = "its answer couldn't be read"


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (_raise(httpx.ConnectError(f"http://{CONTAINER}:8000 refused, key {KEY}")), NO_ANSWER),
        (_raise(httpx.ReadTimeout(f"http://{CONTAINER}:8000 timed out")), NO_ANSWER),
        (lambda r: httpx.Response(500, text=f"boom at http://{CONTAINER} {KEY}"), NO_ANSWER),
        (lambda r: httpx.Response(200, text="not json at all"), UNREADABLE),
        (lambda r: httpx.Response(200, json=["a", "list"]), UNREADABLE),
        (lambda r: httpx.Response(200, json={**OK, "output": {"x": 1}}), UNREADABLE),
        (lambda r: httpx.Response(200, json={**OK, "output": f"my key is {KEY}"}), UNREADABLE),
        (lambda r: httpx.Response(200, json={**OK, "output": f"token {MODEL_KEY}"}), UNREADABLE),
    ],
)
async def test_agent_errors_are_plain(app, agent_calls, reply, reason):
    agent_calls["reply"] = reply
    ctx, pos, member = await _setup(app)
    out = await to_agent.call(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    hid = out.result["handoff_id"]
    error = f"Writer name couldn't finish: {reason}"
    assert out.result == {"ok": False, "handoff_id": hid, "error": error}
    for secret in (KEY, MODEL_KEY, CONTAINER, "http"):
        assert secret not in json.dumps(out.result)
    row = await _row(app, hid)
    assert row.status == "failed"
    stored = json.dumps(jobs.unseal(row.result_json, app.state.settings))
    assert KEY not in stored and CONTAINER not in stored


async def test_run_error_status_passed_on(app, agent_calls):
    agent_calls["reply"] = lambda r: httpx.Response(
        200, json={**OK, "status": "error", "output": None, "error": "The model failed."}
    )
    ctx, pos, member = await _setup(app)
    out = await to_agent.call(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    assert out.result["ok"] is False
    assert out.result["error"] == "Writer name couldn't finish: its run failed"
    assert (await _row(app, out.result["handoff_id"])).status == "failed"


async def test_cost_best_effort_recorded(app, agent_calls):
    ctx, pos, member = await _setup(app)
    async with app.state.sessionmaker() as db:
        runtime_id = await db.scalar(
            AgentRuntime.__table__.select()
            .with_only_columns(AgentRuntime.id)
            .where(AgentRuntime.project_id == member.project_id)
        )
        _plain, token = await issue_token(db, ctx.owner_id, "agent", "Agent", agent_id=runtime_id)
        await db.commit()
        token_id = token.id

    async def event(cost: str, when: datetime | None = None) -> None:
        async with app.state.sessionmaker() as db:
            row = UsageEvent(
                owner_id=ctx.owner_id,
                agent_id=runtime_id,
                token_id=token_id,
                model_id="m",
                cost_usd=Decimal(cost),
                status_code=200,
                latency_ms=1,
                streamed=False,
            )
            if when is not None:
                row.created_at = when
            db.add(row)
            await db.commit()

    await event("0.50", datetime.now(UTC) - timedelta(minutes=5))  # before: not counted

    async def reply(request):
        await event("0.02")
        await event("0.01")
        return httpx.Response(200, json=OK)

    agent_calls["reply"] = reply
    out = await to_agent.call(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    row = await _row(app, out.result["handoff_id"])
    assert row.cost_usd == Decimal("0.03")
    # Kept on the hand-off (the budget counts it there), never charged to the caller's job.
    assert out.cost_usd == Decimal(0)
    async with app.state.sessionmaker() as db:
        assert await chain.budget_left(db, pos.root_job_id) == Decimal("0.97")


@pytest.mark.parametrize("where", ["source", "call"])
async def test_unexpected_errors_end_the_handoff(app, agent_calls, monkeypatch, where):
    from zerolag.runtime.target import RuntimeUnavailable

    if where == "source":

        async def broken(app_, project_id):
            raise RuntimeUnavailable(f"docker at http://{CONTAINER} is down")

        monkeypatch.setattr(activity, "deployed_source", broken)
    else:
        agent_calls["reply"] = _raise(RuntimeError(f"{KEY} at http://{CONTAINER}"))
    ctx, pos, member = await _setup(app)
    out = await to_agent.call(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    hid = out.result["handoff_id"]
    assert out.result == {
        "ok": False,
        "handoff_id": hid,
        "error": "Writer name couldn't finish: it didn't answer",
    }
    row = await _row(app, hid)
    assert row.status == "failed" and row.ended_at is not None


async def test_a_stopped_row_is_not_overwritten_by_the_answer(app, agent_calls):
    """The caller's task (or the sweep) stopped the hand-off mid-call: the late answer
    doesn't move it back."""
    from sqlalchemy import update

    async def reply(request):
        async with app.state.sessionmaker() as db:
            await db.execute(
                update(Handoff).where(Handoff.status == "running").values(status="stopped")
            )
            await db.commit()
        return httpx.Response(200, json=OK)

    agent_calls["reply"] = reply
    ctx, pos, member = await _setup(app)
    out = await to_agent.call(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    row = await _row(app, out.result["handoff_id"])
    assert row.status == "stopped" and row.result_json is None


@pytest.mark.parametrize("stored", [False, True])
async def test_a_stopped_call_keeps_its_cost_and_tells_the_caller(
    app, agent_calls, monkeypatch, stored
):
    """Stopped mid-call: its cost still counts against the task's budget, and the caller
    hears it was stopped (not the late answer)."""
    from sqlalchemy import update

    async def spent(app_, owner_id, project_id, start, end):
        return Decimal("0.04")

    monkeypatch.setattr(to_agent, "_spent", spent)
    stopped = "Writer name couldn't finish: it was stopped"

    async def reply(request):
        values: dict = {"status": "stopped"}
        if stored:  # as `lifecycle.stop` leaves it
            values["result_json"] = jobs.seal({"error": stopped}, app.state.settings)
        async with app.state.sessionmaker() as db:
            await db.execute(update(Handoff).where(Handoff.status == "running").values(**values))
            await db.commit()
        return httpx.Response(200, json=OK)

    agent_calls["reply"] = reply
    ctx, pos, member = await _setup(app)
    out = await to_agent.call(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    hid = out.result["handoff_id"]
    assert out.result == {"ok": False, "handoff_id": hid, "error": stopped}
    row = await _row(app, hid)
    assert row.status == "stopped" and row.cost_usd == Decimal("0.04")
    async with app.state.sessionmaker() as db:
        assert await chain.budget_left(db, pos.root_job_id) == Decimal("0.96")
