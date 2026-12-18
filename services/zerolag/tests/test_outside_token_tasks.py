"""Outside access plan 3, Task 4: tasks a personal token starts, on an AI employee or on
Delegate; Delegate's questions end the task with `question` set, and `reply` carries on in
the same thread as a new task."""

# ruff: noqa: F401, F811

from datetime import UTC, datetime, timedelta
from decimal import Decimal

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
from zerolag.employees.models import Employee
from zerolag.outside import intake, token_use, tokens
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
            permissions=["use", "delegate"] if delegate else ["use"],
            all_agents=all_ and ids is None,
            project_ids=[(await db.get(Employee, i)).project_id for i in (ids or [])],
            daily_cap_usd=Decimal("10.00"),
            confirm_risky=True,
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
            update(PersonalToken)
            .where(PersonalToken.id == token.id)
            .values(project_ids=[two.project_id])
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
            update(PersonalToken)
            .where(PersonalToken.id == token.id)
            .values(project_ids=[one.project_id])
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


async def test_token_task_views_wrap_approval_titles_and_key_views_dont(krunning):
    """The agent wrote an approval's title: /v1 and /mcp (personal tokens) get it wrapped as
    untrusted data; employee-key REST, A2A and webhooks keep the plain string."""
    app = krunning
    employee, token = await _token_employee(app, KB_PLAN)
    Script(app, [PLAN], [_write()], [FINAL])
    task = await intake.start(app, employee, token, {"input": "Save the Acme note."}, None)
    waiting = await _until(app, task.id, "waiting")
    shown = await token_use.get_task(app, token, task.id)
    title = 'Save "Acme" to Clients'
    assert shown["approvals"] == [
        {"title": {"untrusted": True, "data": title}, "decision": "pending"}
    ]
    assert shown["approval"]["title"] == {"untrusted": True, "data": title}
    plain = await ot.view(app, waiting)
    assert plain["approvals"] == [{"title": title, "decision": "pending"}]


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
        shown = (await c.get(f"/api/assistant/threads/{on_delegate.thread_id}")).json()
        assert shown["outside"] is True and shown["source"] == "From outside · Claude Code"
    finally:
        await c.aclose()


async def test_authenticate_and_commit_records_last_used(app):
    owner, _ = await _owner(app)
    async with app.state.sessionmaker() as db:
        token, plaintext = await tokens.create(
            db,
            owner,
            name="Claude Code",
            permissions=["use"],
            all_agents=True,
            project_ids=[],
            daily_cap_usd=Decimal("10.00"),
            confirm_risky=True,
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


async def _asked(app, token) -> EmployeeTask:
    Script(app, [ASK], [FINAL])
    task = await intake.start(app, None, token, {"input": "Book the usual report."}, None)
    return await _until(app, task.id, "succeeded")


async def _queued_reply(app, asked: EmployeeTask, created_at: datetime) -> str:
    """A reply row on `asked`'s thread, queued since `created_at` (never started)."""
    async with app.state.sessionmaker() as db:
        row = EmployeeTask(
            owner_id=asked.owner_id,
            token_id=asked.token_id,
            thread_id=asked.thread_id,
            status="queued",
            input_json=ot.jobs.seal({"input": "March.", "data": None}, app.state.settings),
            limits_json=asked.limits_json,
            created_at=created_at,
        )
        db.add(row)
        await db.commit()
        return row.id


def test_the_expiry_query_is_correlated_to_each_task():
    from sqlalchemy.dialects import postgresql

    sql = str(ot.stale_queued(datetime.now(UTC)).compile(dialect=postgresql.dialect()))
    assert "employee_tasks AS employee_tasks_1, employee_tasks" not in sql
    assert "employee_tasks_1.id != employee_tasks.id" in sql


async def test_a_stale_reply_expires_though_its_thread_has_the_answered_job(running_app):
    app = running_app
    owner, _ = await _owner(app)
    token = await _token(app, owner, delegate=True)
    asked = await _asked(app, token)
    old = datetime.now(UTC) - timedelta(hours=ot.QUEUE_HOURS + 1)
    stale = await _queued_reply(app, asked, old)
    async with app.state.sessionmaker() as db:
        found = (await db.scalars(ot.stale_queued(datetime.now(UTC)))).all()
    assert [t.id for t in found] == [stale]  # the answered task's job isn't the reply's
    await ot.drain(app, datetime.now(UTC))
    assert (await _task(app, stale)).status == "expired"
    # An expired reply never started: the question is still open, and can be answered.
    again = await ot.reply(app, token, asked.id, "March, please.")
    assert (await _until(app, again.id, "succeeded")).thread_id == asked.thread_id


async def test_a_reply_that_ended_without_a_job_leaves_the_question_open(running_app):
    app = running_app
    owner, _ = await _owner(app)
    token = await _token(app, owner, delegate=True)
    asked = await _asked(app, token)
    first = await _queued_reply(app, asked, datetime.now(UTC))
    with pytest.raises(OutsideRefused) as e:  # a queued reply holds the question
        await ot.reply(app, token, asked.id, "April.")
    assert e.value.status == 409
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(EmployeeTask).where(EmployeeTask.id == first).values(status="failed")
        )
        await db.commit()
    again = await ot.reply(app, token, asked.id, "March, please.")
    assert (await _until(app, again.id, "succeeded")).status == "succeeded"


async def test_key_tasks_never_get_a_question(running_app):
    app = running_app
    employee, key = await _outside(app)
    async with app.state.sessionmaker() as db:
        thread = AssistantThread(
            owner_id=employee.owner_id, agent_id=employee.project_id, outside=True
        )
        db.add(thread)
        await db.flush()
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=employee.owner_id,
            agent_id=employee.project_id,
            kind=employee_spec.KIND,
            model="m",
            status="done",
            outside=True,
            max_steps=1,
            max_usd=1,
            max_seconds=60,
            input_json=ot.jobs.seal([], app.state.settings),
        )
        db.add(job)
        await db.flush()
        await ot.jobs.post_message(
            db, app.state.settings, thread.id, "question", {"text": "Which?"}, job_id=job.id
        )
        task = EmployeeTask(
            employee_id=employee.id,
            owner_id=employee.owner_id,
            key_id=key.id,
            thread_id=thread.id,
            status="running",
            input_json=ot.jobs.seal({"input": "x"}, app.state.settings),
            limits_json={},
        )
        db.add(task)
        await db.flush()
        assert await ot._sync(db, app, task, job)
        await db.commit()
    done = await _task(app, task.id)
    assert done.status == "succeeded" and done.question_json is None
    assert (await ot.view(app, done))["question"] is None


async def test_two_concurrent_replies_make_one_task(running_app):
    import asyncio

    app = running_app
    owner, _ = await _owner(app)
    token = await _token(app, owner, delegate=True)
    asked = await _asked(app, token)
    got = await asyncio.gather(
        ot.reply(app, token, asked.id, "March."),
        ot.reply(app, token, asked.id, "April."),
        return_exceptions=True,
    )
    made = [g for g in got if isinstance(g, EmployeeTask)]
    refused = [g for g in got if isinstance(g, OutsideRefused)]
    assert len(made) == 1 and len(refused) == 1, got
    assert (refused[0].status, refused[0].sentence) == (409, NOT_WAITING)
    async with app.state.sessionmaker() as db:
        on_thread = (
            await db.scalars(select(EmployeeTask).where(EmployeeTask.thread_id == asked.thread_id))
        ).all()
    assert len(on_thread) == 2
