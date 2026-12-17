"""Level 9 plan 3, Task 1: a sent-back hand-off is feedback for its member (`source="handoff"`),
at most one item per sent-back hand-off, and Level 8 always asks about what it taught."""

import contextvars

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import func, select, update
from test_handoffs_tools import _delegate_ctx, _job, _tool, _world

from zerolag.assistant import runtime as jobs
from zerolag.autonomy import decide
from zerolag.config import Settings
from zerolag.employees import spec as employee_spec
from zerolag.feedback import sorter, store
from zerolag.feedback.models import FeedbackItem
from zerolag.handoffs import feedback as handoff_feedback
from zerolag.handoffs import tools as ask
from zerolag.handoffs.models import Handoff
from zerolag.improve.models import Improvement
from zerolag.runtime import activity

KEY = "zl_agent_key_feedback"
FIX = "Use the customer's name, not 'Sir'."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


@pytest.fixture(autouse=True)
def sorted_items(monkeypatch) -> list[str]:
    started: list[str] = []
    monkeypatch.setattr(sorter, "start", lambda app, item_id: started.append(item_id) or True)
    return started


class FakeTarget:
    async def url(self, name: str) -> str:
        return f"http://{name}:8000"


@pytest.fixture
def deployed_agent(app, monkeypatch):
    """Every deployed agent answers with a fresh run id each call."""
    state: dict = {"calls": 0, "run_id": None}

    async def handler(request: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        return httpx.Response(
            200,
            json={
                "run_id": state["run_id"] or f"run_{state['calls']}",
                "status": "succeeded",
                "output": f"Dear Sir, draft {state['calls']}.",
            },
        )

    app.state.target = FakeTarget()
    app.state.agent_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def source(app_, project_id):
        return activity._Source("deployed", "zl-deployed-x", KEY, [KEY])

    monkeypatch.setattr(activity, "deployed_source", source)
    return state


async def _items(app) -> list[FeedbackItem]:
    async with app.state.sessionmaker() as db:
        return list(await db.scalars(select(FeedbackItem).order_by(FeedbackItem.created_at)))


async def test_first_ask_records_nothing(app, deployed_agent, sorted_items):
    owner_id, _sales, _writer, _drafter = await _world(app)
    ctx = await _delegate_ctx(app, owner_id)
    tools, _ = await ask.ask_tools(ctx)
    out = await _tool(tools, "Drafter").run(ctx, {"request": "Draft it."})
    assert out.result["ok"] is True
    assert await _items(app) == [] and sorted_items == []


async def test_send_back_records_feedback_for_agent_member(app, deployed_agent, sorted_items):
    owner_id, _sales, _writer, drafter = await _world(app)
    ctx = await _delegate_ctx(app, owner_id)
    tool = _tool((await ask.ask_tools(ctx))[0], "Drafter")
    first = (await tool.run(ctx, {"request": "Draft it."})).result
    hid = first["handoff_id"]
    async with app.state.sessionmaker() as db:
        row = await db.get(Handoff, hid)
        stored = jobs.unseal(row.result_json, app.state.settings)
    assert stored == {"text": "Dear Sir, draft 1.", "run_id": "run_1"}
    again = await tool.run(
        ctx, {"request": "Draft it.", "send_back": {"handoff_id": hid, "what_to_fix": FIX}}
    )
    assert again.result["ok"] is True
    (item,) = await _items(app)
    assert (item.project_id, item.owner_id, item.source, item.origin) == (
        drafter,
        owner_id,
        "handoff",
        "handoff",
    )
    assert (item.run_id, item.rating, item.handoff_id) == ("run_1", "down", hid)
    content = store.content_of(item, app.state.settings)
    assert content["correction"] == FIX
    assert content["input"] == "Draft it."
    assert content["output"] == "Dear Sir, draft 1."
    assert content["userId"] is None
    assert sorted_items == [item.id]


async def test_send_back_records_feedback_for_employee_member(app, sorted_items):
    """Writer is an AI employee: its earlier answer was its hand-off job's; the send-back
    queues a new hand-off (no runner here) and records the feedback on the earlier job."""
    owner_id, _sales, writer, _drafter = await _world(app)
    ctx = await _delegate_ctx(app, owner_id)
    tool = _tool((await ask.ask_tools(ctx))[0], "Writer job")
    first = await tool.run(ctx, {"request": "Write the summary."})
    hid = first.wait.ref
    async with app.state.sessionmaker() as db:
        row = await db.get(Handoff, hid)
        job = await _job(db, owner_id, row.thread_id, writer, employee_spec.KIND)
        row.job_id, row.status = job.id, "done"
        row.result_json = jobs.seal({"text": "Summary, Sir."}, app.state.settings)
        await db.commit()
        job_id = job.id
    again = await tool.run(
        ctx,
        {"request": "Write the summary.", "send_back": {"handoff_id": hid, "what_to_fix": FIX}},
    )
    assert again.wait is not None
    (item,) = await _items(app)
    assert (item.project_id, item.source, item.run_id, item.handoff_id) == (
        writer,
        "handoff",
        job_id,
        hid,
    )
    content = store.content_of(item, app.state.settings)
    assert (content["correction"], content["input"], content["output"]) == (
        FIX,
        "Write the summary.",
        "Summary, Sir.",
    )
    assert sorted_items == [item.id]


async def test_send_back_feedback_once_per_handoff(app, deployed_agent, sorted_items):
    """Sent back twice: one item per sent-back hand-off, none added on a repeat."""
    owner_id, _sales, _writer, _drafter = await _world(app)
    ctx = await _delegate_ctx(app, owner_id)
    tool = _tool((await ask.ask_tools(ctx))[0], "Drafter")
    first = (await tool.run(ctx, {"request": "Draft it."})).result
    second = (
        await tool.run(
            ctx,
            {
                "request": "Draft it.",
                "send_back": {"handoff_id": first["handoff_id"], "what_to_fix": FIX},
            },
        )
    ).result
    await tool.run(
        ctx,
        {
            "request": "Draft it.",
            "send_back": {"handoff_id": second["handoff_id"], "what_to_fix": "Shorter."},
        },
    )
    items = await _items(app)
    assert [(i.handoff_id, i.run_id) for i in items] == [
        (first["handoff_id"], "run_1"),
        (second["handoff_id"], "run_2"),
    ]
    # a retried step records nothing more
    async with app.state.sessionmaker() as db:
        row = await db.get(Handoff, first["handoff_id"])
        assert await handoff_feedback.record_send_back(app, db, row, FIX) is None
        assert await db.scalar(select(func.count()).select_from(FeedbackItem)) == 2
    assert len(sorted_items) == 2


async def test_handoff_feedback_always_asks(app, deployed_agent):
    owner_id, _sales, _writer, drafter = await _world(app)
    ctx = await _delegate_ctx(app, owner_id)
    tool = _tool((await ask.ask_tools(ctx))[0], "Drafter")
    first = (await tool.run(ctx, {"request": "Draft it."})).result
    await tool.run(
        ctx,
        {
            "request": "Draft it.",
            "send_back": {"handoff_id": first["handoff_id"], "what_to_fix": FIX},
        },
    )
    (item,) = await _items(app)
    row = Improvement(
        project_id=drafter,
        owner_id=owner_id,
        base_version_id="none",
        old_rules="- Be kind.",
        new_rules="- Be kind.\n- Use the customer's name.",
        feedback_ids=[item.id],
    )
    async with app.state.sessionmaker() as db:
        assert await decide.ask_reason(db, row, None) == decide.FROM_CALLERS
        await db.execute(
            update(FeedbackItem).where(FeedbackItem.id == item.id).values(source="owner")
        )
        assert await decide.ask_reason(db, row, None) is None


async def test_agent_run_id_must_be_plain(app, deployed_agent, sorted_items):
    """A run id that isn't a plain id isn't kept, and its send-back records no item."""
    owner_id, _sales, _writer, _drafter = await _world(app)
    deployed_agent["run_id"] = "../runs/1?x=<b>"
    ctx = await _delegate_ctx(app, owner_id)
    tool = _tool((await ask.ask_tools(ctx))[0], "Drafter")
    first = (await tool.run(ctx, {"request": "Draft it."})).result
    async with app.state.sessionmaker() as db:
        row = await db.get(Handoff, first["handoff_id"])
        assert jobs.unseal(row.result_json, app.state.settings) == {"text": "Dear Sir, draft 1."}
    again = await tool.run(
        ctx,
        {
            "request": "Draft it.",
            "send_back": {"handoff_id": first["handoff_id"], "what_to_fix": FIX},
        },
    )
    assert again.result["ok"] is True  # the send-back itself goes ahead
    assert await _items(app) == [] and sorted_items == []


STEP = contextvars.ContextVar("step", default=None)


async def test_sorter_starts_outside_the_calling_context(app, deployed_agent, monkeypatch):
    seen: list = []
    monkeypatch.setattr(sorter, "start", lambda app, item_id: seen.append(STEP.get()) or True)
    owner_id, _sales, _writer, _drafter = await _world(app)
    ctx = await _delegate_ctx(app, owner_id)
    tool = _tool((await ask.ask_tools(ctx))[0], "Drafter")
    first = (await tool.run(ctx, {"request": "Draft it."})).result
    STEP.set("the ask tool's step")
    await tool.run(
        ctx,
        {
            "request": "Draft it.",
            "send_back": {"handoff_id": first["handoff_id"], "what_to_fix": FIX},
        },
    )
    assert seen == [None]
