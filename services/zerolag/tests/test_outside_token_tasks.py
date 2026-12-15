"""Outside access plan 3, Task 4: tasks a personal token starts, on an AI employee or on
Delegate; Delegate's questions end the task with `question` set, and `reply` carries on in
the same thread as a new task."""

# ruff: noqa: F401, F811

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select, update
from test_assistant_brain import PLAN, Script, use
from test_employees import _employee
from test_memory_jobs import FINAL, _owner
from test_outside_keys import _signed_in, _user_id
from test_outside_routes import settings_low_limits
from test_outside_tasks import (
    KB_PLAN,
    _card,
    _create,
    _outside,
    _task,
    _until,
    _write,
    gate,
    krunning,
    running_app,
    settings,
)

from zerolag.assistant import tools as brain
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.connections.approval_routes import _sources
from zerolag.employees import spec as employee_spec
from zerolag.outside import intake, tokens
from zerolag.outside import tasks as ot
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import EmployeeTask, PersonalToken

ASK = use("ask_person", {"question": "Which month should I use?"})
NOT_WAITING = "That task isn't waiting for a reply."


async def _token(app, owner: str, *, name="Claude Code", delegate=False, ids=None, all_=True):
    async with app.state.sessionmaker() as db:
        token, _plaintext = await tokens.create(
            db,
            owner,
            name=name,
            all_employees=all_ and ids is None,
            employee_ids=ids or [],
            delegate=delegate,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        await db.commit()
    return token


async def _token_employee(app, plan=None):
    """An employee (outside access left off: a token doesn't need it) and a token for it."""
    owner, _ = await _owner(app)
    employee = await _employee(app, owner, plan)
    return employee, await _token(app, owner)


async def _thread(app, thread_id: str) -> AssistantThread:
    async with app.state.sessionmaker() as db:
        thread = await db.get(AssistantThread, thread_id)
    assert thread is not None
    return thread


async def _jobs_on(app, thread_id: str) -> list[AssistantJob]:
    async with app.state.sessionmaker() as db:
        return list(
            (
                await db.scalars(
                    select(AssistantJob)
                    .where(AssistantJob.thread_id == thread_id)
                    .order_by(AssistantJob.created_at)
                )
            ).all()
        )


async def test_a_token_task_on_an_employee_runs_like_a_key_task(running_app):
    app = running_app
    employee, token = await _token_employee(app)
    assert not employee.outside_enabled
    model = Script(app, [FINAL])
    task = await intake.start(app, employee, token, {"input": "Sort the new leads."}, None)
    assert task.token_id == token.id and task.key_id is None
    assert task.employee_id == employee.id and task.webhook_url is None
    done = await _until(app, task.id, "succeeded")
    view = await ot.view(app, done)
    assert view["result"] == {"text": "Done.", "data": None} and view["question"] is None
    thread = await _thread(app, done.thread_id)
    assert thread.outside and thread.agent_id == employee.project_id
    assert thread.title == "From outside: Sort the new leads."
    (job,) = await _jobs_on(app, done.thread_id)
    assert job.kind == employee_spec.KIND and job.outside
    first = model.seen[0][0]["content"]
    assert '("Claude Code")' in first and "<untrusted_data>" in first
    assert (await intake.own_task(app, token, task.id)).id == task.id
    # A token can't send a webhook.
    with pytest.raises(OutsideRefused) as e:
        await intake.start(
            app, employee, token, {"input": "x", "webhook_url": "https://example.com/h"}, None
        )
    assert (e.value.status, e.value.sentence) == (400, intake.UNKNOWN_FIELD)


async def test_a_token_task_needs_the_employee_in_reach_and_the_token_live(running_app):
    app = running_app
    owner, _ = await _owner(app)
    one = await _employee(app, owner)
    two = await _employee(app, owner)
    token = await _token(app, owner, ids=[one.id])
    with pytest.raises(OutsideRefused) as e:
        await intake.start(app, two, token, {"input": "Sort."}, None)
    assert e.value.status == 404
    # Queued tasks whose token died, or whose employee left its reach, are cancelled at start.
    opened = gate(app, [FINAL])
    busy = [await intake.start(app, one, token, {"input": f"busy {i}"}, None) for i in range(2)]
    queued = [await intake.start(app, one, token, {"input": f"q {i}"}, None) for i in range(2)]
    assert [t.status for t in queued] == ["queued", "queued"]
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(PersonalToken).where(PersonalToken.id == token.id).values(employee_ids=[two.id])
        )
        await db.commit()
    opened.set()
    for t in busy:
        await _until(app, t.id, "succeeded")
    for t in queued:
        ended = await _until(app, t.id, "cancelled")
        assert (await ot.view(app, ended))["error"] == ot.OUT_OF_REACH
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(PersonalToken).where(PersonalToken.id == token.id).values(employee_ids=[one.id])
        )
        await db.commit()
    opened = gate(app, [FINAL])
    busy = [await intake.start(app, one, token, {"input": f"busy {i}"}, None) for i in range(2)]
    late = await intake.start(app, one, token, {"input": "late"}, None)
    assert late.status == "queued"
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(PersonalToken)
            .where(PersonalToken.id == token.id)
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()
    opened.set()
    ended = await _until(app, late.id, "cancelled")
    assert (await ot.view(app, ended))["error"] == ot.TOKEN_EXPIRED


async def test_a_delegate_task_runs_on_an_outside_thread_as_the_assistant(running_app):
    app = running_app
    owner, _ = await _owner(app)
    token = await _token(app, owner, delegate=True)
    model = Script(app, [FINAL])
    task = await intake.start(app, None, token, {"input": "Find the cheapest flight."}, None)
    assert task.employee_id is None and task.token_id == token.id
    done = await _until(app, task.id, "succeeded")
    assert (await ot.view(app, done))["result"] == {"text": "Done.", "data": None}
    thread = await _thread(app, done.thread_id)
    assert thread.outside and thread.agent_id is None and thread.owner_id == owner
    assert thread.title == "From outside: Find the cheapest flight."
    (job,) = await _jobs_on(app, done.thread_id)
    assert job.kind == brain.KIND and job.outside
    first = model.seen[0][0]["content"]
    assert '("Claude Code")' in first and "<untrusted_data>" in first
    assert "propose_employee" not in model.tools[0]


async def test_a_token_without_delegate_cant_start_delegate_tasks(running_app):
    app = running_app
    owner, _ = await _owner(app)
    token = await _token(app, owner)
    with pytest.raises(OutsideRefused) as e:
        await intake.start(app, None, token, {"input": "Find a flight."}, None)
    assert (e.value.status, e.value.sentence) == (403, intake.NO_DELEGATE)


async def test_a_delegate_question_ends_the_task_with_question_set(running_app):
    app = running_app
    owner, _ = await _owner(app)
    token = await _token(app, owner, delegate=True)
    Script(app, [ASK])
    task = await intake.start(app, None, token, {"input": "Book the usual report."}, None)
    done = await _until(app, task.id, "succeeded")
    assert done.question_json is not None
    view = await ot.view(app, done)
    assert view["question"] == "Which month should I use?" and view["result"] is None


async def test_reply_continues_the_same_thread_as_a_new_task(running_app):
    app = running_app
    owner, _ = await _owner(app)
    token = await _token(app, owner, delegate=True)
    model = Script(app, [ASK], [FINAL])
    task = await intake.start(app, None, token, {"input": "Book the usual report."}, None)
    asked = await _until(app, task.id, "succeeded")
    again = await ot.reply(app, token, asked.id, "March, please.")
    assert again.id != asked.id and again.thread_id == asked.thread_id
    assert again.token_id == token.id and again.employee_id is None
    done = await _until(app, again.id, "succeeded")
    assert (await ot.view(app, done))["result"] == {"text": "Done.", "data": None}
    assert (await ot.view(app, done))["question"] is None
    first, second = await _jobs_on(app, asked.thread_id)
    assert first.id == asked.job_id and second.id == done.job_id
    # The first task is unchanged by the second's job.
    assert (await _task(app, asked.id)).status == "succeeded"
    assert (await _task(app, asked.id)).job_id == first.id
    # The reply's job sees the request, the question, and the answer as untrusted data.
    messages = [m for m in model.seen if m[0]["role"] == "user"][-1]
    assert "Book the usual report." in messages[0]["content"]
    assert messages[1] == {"role": "assistant", "content": "Which month should I use?"}
    assert "March, please." in messages[2]["content"]
    assert "<untrusted_data>" in messages[2]["content"]
    # One thread, still one title.
    async with app.state.sessionmaker() as db:
        threads = (
            await db.scalars(select(AssistantThread).where(AssistantThread.owner_id == owner))
        ).all()
    assert len([t for t in threads if t.outside]) == 1
    # A question is answered once.
    with pytest.raises(OutsideRefused) as e:
        await ot.reply(app, token, asked.id, "April.")
    assert (e.value.status, e.value.sentence) == (409, NOT_WAITING)


async def test_reply_is_refused_without_a_question_or_for_another_token(running_app):
    app = running_app
    owner, _ = await _owner(app)
    token = await _token(app, owner, delegate=True)
    other = await _token(app, owner, name="Cursor", delegate=True)
    Script(app, [FINAL])
    plain = await _until(
        app, (await intake.start(app, None, token, {"input": "Just do it."}, None)).id, "succeeded"
    )
    with pytest.raises(OutsideRefused) as e:
        await ot.reply(app, token, plain.id, "More.")
    assert (e.value.status, e.value.sentence) == (409, NOT_WAITING)
    Script(app, [ASK])
    asked = await _until(
        app, (await intake.start(app, None, token, {"input": "Book it."}, None)).id, "succeeded"
    )
    with pytest.raises(OutsideRefused) as e:
        await ot.reply(app, other, asked.id, "March.")
    assert (e.value.status, e.value.sentence) == (404, intake.TASK_NOT_FOUND)
    with pytest.raises(OutsideRefused) as e:
        await intake.own_task(app, other, asked.id)
    assert e.value.status == 404
    with pytest.raises(OutsideRefused) as e:
        await ot.reply(app, token, asked.id, "   ")
    assert e.value.status == 422


async def test_token_tasks_count_their_own_hourly_limit(running_app, settings_low_limits):
    app = running_app
    employee, key = await _outside(app)
    token = await _token(app, employee.owner_id, delegate=True)
    gate(app, [FINAL])
    for _ in range(2):
        await intake.start(app, employee, key, {"input": "Sort."}, None)
    # The key's tasks don't count toward the token's limit, and the reverse.
    await intake.start(app, employee, token, {"input": "Sort."}, None)
    await intake.start(app, None, token, {"input": "Plan."}, None)
    with pytest.raises(OutsideRefused) as e:
        await intake.start(app, employee, token, {"input": "Sort."}, None)
    assert (e.value.status, e.value.sentence) == (429, intake.TOO_FAST_TOKEN)
    with pytest.raises(OutsideRefused) as e:
        await intake.start(app, employee, key, {"input": "Sort."}, None)
    assert e.value.status == 429


async def test_delegate_tasks_queue_per_owner_and_start_when_a_slot_frees(running_app):
    app = running_app
    owner, _ = await _owner(app)
    token = await _token(app, owner, delegate=True)
    opened = gate(app, [FINAL])
    started = [await intake.start(app, None, token, {"input": f"t {i}"}, None) for i in range(2)]
    third = await intake.start(app, None, token, {"input": "third"}, None)
    assert third.status == "queued" and third.thread_id is None
    opened.set()
    for t in started:
        await _until(app, t.id, "succeeded")
    await _until(app, third.id, "succeeded")


async def test_approval_cards_name_the_token(krunning):
    app = krunning
    employee, token = await _token_employee(app, KB_PLAN)
    Script(app, [PLAN], [_write()], [FINAL])
    task = await intake.start(app, employee, token, {"input": "Save the Acme note."}, None)
    waiting = await _until(app, task.id, "waiting")
    approval, _item = await _card(app, waiting.thread_id)
    async with app.state.sessionmaker() as db:
        assert await _sources(db, [approval]) == {approval.id: "From outside · Claude Code"}


async def test_work_recent_tasks_and_delegate_history_name_the_token(running_app):
    app = running_app
    c = await _signed_in(app, "owner@example.com")
    try:
        owner = await _user_id(app, "owner@example.com")
        employee = await _employee(app, owner)
        token = await _token(app, owner, delegate=True)
        Script(app, [FINAL])
        on_employee = await intake.start(app, employee, token, {"input": "Sort the leads."}, None)
        on_delegate = await intake.start(app, None, token, {"input": "Plan my week."}, None)
        on_employee = await _until(app, on_employee.id, "succeeded")
        on_delegate = await _until(app, on_delegate.id, "succeeded")
        runs = (await c.get(f"/api/employees/{employee.id}")).json()["runs"]
        assert [(r["routine_name"], r["title"]) for r in runs] == [
            ("From outside · Claude Code", "Sort the leads.")
        ]
        recent = (await c.get(f"/api/employees/{employee.project_id}/outside")).json()
        assert [t["key_name"] for t in recent["recent_tasks"]] == ["Claude Code"]
        threads = (await c.get("/api/assistant/threads")).json()["threads"]
        (row,) = [t for t in threads if t["id"] == on_delegate.thread_id]
        assert row["outside"] is True and row["source"] == "From outside · Claude Code"
        assert row["title"] == "From outside: Plan my week."
        assert all(t["source"] is None for t in threads if t["id"] != on_delegate.thread_id)
    finally:
        await c.aclose()


async def test_authenticate_and_commit_records_last_used(app):
    owner, _ = await _owner(app)
    async with app.state.sessionmaker() as db:
        token, plaintext = await tokens.create(
            db,
            owner,
            name="Claude Code",
            all_employees=True,
            employee_ids=[],
            delegate=False,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        await db.commit()
    got = await tokens.authenticate_and_commit(app, plaintext)
    assert got.id == token.id and got.name == "Claude Code"
    async with app.state.sessionmaker() as db:
        assert (await db.get(PersonalToken, token.id)).last_used_at is not None
    with pytest.raises(OutsideRefused) as e:
        await tokens.authenticate_and_commit(app, "zlp_nope")
    assert e.value.status == 401
