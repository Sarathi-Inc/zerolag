"""Native task agents' tables: a row each, the scope key, and cascade with the project."""

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from zerolag.accounts.models import User
from zerolag.agents.models import (
    NativeTask,
    NativeTaskEvent,
    NativeTaskItem,
    NativeTaskNote,
    NativeTaskTurn,
    NativeWebhookDelivery,
)
from zerolag.agents.task.store import TERMINAL
from zerolag.agents.version import RUNTIME_VERSION
from zerolag.builder.models import Project
from zerolag.config import Settings
from zerolag.runtime.models import AgentRuntime


async def _project(app) -> str:
    async with app.state.sessionmaker() as db:
        user = User(email="o@x.io", password_hash="x")
        db.add(user)
        await db.flush()
        project = Project(owner_id=user.id, title="t", prompt="p")
        db.add(project)
        await db.commit()
        return project.id


def _task(pid: str, env="deployed", session="", id="task_1", key=None) -> NativeTask:
    return NativeTask(
        project_id=pid,
        env=env,
        session=session,
        id=id,
        shape="research",
        input={"q": "x"},
        idempotency_key=key,
        runtime_version="agents-2",
    )


async def _children(db, task: NativeTask) -> list:
    await db.flush()
    return [
        NativeTaskEvent(task_pk=task.seq, seq=1, type="started", key="k1", data={"a": 1}),
        NativeTaskItem(task_pk=task.seq, index=0, input={"x": 1}),
        NativeTaskTurn(task_pk=task.seq, step_key="s1", messages=[{"role": "user"}]),
        NativeTaskNote(task_pk=task.seq, text="hello"),
        NativeWebhookDelivery(task_pk=task.seq, event="done", webhook_id="w1"),
    ]


async def test_task_tables_round_trip(app) -> None:
    pid = await _project(app)
    async with app.state.sessionmaker() as db:
        task = _task(pid)
        db.add(task)
        db.add_all(await _children(db, task))
        await db.commit()
    async with app.state.sessionmaker() as db:
        t = (await db.execute(select(NativeTask))).scalar_one()
        assert t.seq and t.status == "queued" and t.created_at and t.cost_usd == 0
        assert t.event_seq == 0 and t.tokens_in == 0 and t.result is None
        assert t.build_id is None and t.runtime_version == "agents-2"
        assert (await db.execute(select(NativeTaskEvent))).scalar_one().data == {"a": 1}
        assert (await db.execute(select(NativeTaskItem))).scalar_one().status == "queued"
        assert (await db.execute(select(NativeTaskTurn))).scalar_one().step_key == "s1"
        note = (await db.execute(select(NativeTaskNote))).scalar_one()
        assert note.kind == "note" and note.at
        d = (await db.execute(select(NativeWebhookDelivery))).scalar_one()
        assert d.attempt == 1 and d.status_code is None


async def test_event_seq_and_key_unique(app) -> None:
    pid = await _project(app)
    async with app.state.sessionmaker() as db:
        task = _task(pid)
        db.add(task)
        await db.flush()
        db.add(NativeTaskEvent(task_pk=task.seq, seq=1, type="a", key="k"))
        await db.commit()
        pk = task.seq
    for seq, key in ((1, "other"), (2, "k")):
        async with app.state.sessionmaker() as db:
            db.add(NativeTaskEvent(task_pk=pk, seq=seq, type="a", key=key))
            with pytest.raises(IntegrityError):
                await db.commit()
    async with app.state.sessionmaker() as db:
        db.add_all(
            [
                NativeTaskEvent(task_pk=pk, seq=2, type="a", key=None),
                NativeTaskEvent(task_pk=pk, seq=3, type="a", key=None),
            ]
        )
        await db.commit()


async def test_task_rows_go_with_the_project(app) -> None:
    pid = await _project(app)
    async with app.state.sessionmaker() as db:
        task = _task(pid)
        db.add(task)
        db.add_all(await _children(db, task))
        await db.commit()
    async with app.state.sessionmaker() as db:
        await db.delete(await db.get(Project, pid))
        await db.commit()
    async with app.state.sessionmaker() as db:
        for model in (
            NativeTask,
            NativeTaskEvent,
            NativeTaskItem,
            NativeTaskTurn,
            NativeTaskNote,
            NativeWebhookDelivery,
        ):
            assert (await db.execute(select(func.count()).select_from(model))).scalar_one() == 0


async def test_idempotency_key_unique_per_scope(app) -> None:
    pid = await _project(app)
    async with app.state.sessionmaker() as db:
        db.add(_task(pid, key="k"))
        await db.commit()
    async with app.state.sessionmaker() as db:
        db.add_all(
            [
                _task(pid, env="preview", session="s1", id="t2", key="k"),
                _task(pid, id="t3", key="other"),
                _task(pid, id="t4", key=None),
                _task(pid, id="t5", key=None),
            ]
        )
        await db.commit()
    async with app.state.sessionmaker() as db:
        db.add(_task(pid, id="t6", key="k"))
        with pytest.raises(IntegrityError):
            await db.commit()
    async with app.state.sessionmaker() as db:
        db.add(_task(pid, id="task_1", key="z"))
        with pytest.raises(IntegrityError):
            await db.commit()


async def test_task_ids_are_unique_across_scopes_and_indexed(app) -> None:
    """Steps, cancels and restarts find a task by its id alone: one id, one row, by index;
    and the admission scan over unfinished tasks has its own partial index."""
    pid = await _project(app)
    async with app.state.sessionmaker() as db:
        db.add(_task(pid, id="task_same"))
        await db.commit()
    async with app.state.sessionmaker() as db:
        db.add(_task(pid, env="preview", session="s1", id="task_same"))
        with pytest.raises(IntegrityError):
            await db.commit()
    async with app.state.sessionmaker() as db:
        rows = (
            await db.execute(
                text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'native_tasks'")
            )
        ).all()
    defs = {name: d for name, d in rows}
    assert any("UNIQUE" in d and d.endswith("(id)") for d in defs.values()), defs
    unfinished = defs.get("ix_native_tasks_unfinished", "")
    assert "WHERE" in unfinished
    assert all(f"'{status}'" in unfinished for status in TERMINAL), unfinished


async def test_env_is_checked(app) -> None:
    pid = await _project(app)
    async with app.state.sessionmaker() as db:
        db.add(_task(pid, env="other"))
        with pytest.raises(IntegrityError):
            await db.commit()


def test_settings_and_runtime_version() -> None:
    s = Settings()
    assert (s.agent_tasks_per_owner_max, s.agent_tasks_max, s.agent_items_max) == (5, 20, 40)
    assert RUNTIME_VERSION == "agents-2"
    assert "webhook_secret_sealed" in AgentRuntime.__table__.c
