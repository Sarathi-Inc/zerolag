"""Native agents' tables: a row each, the scope key, and cascade with the project."""

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from zerolag.accounts.models import User
from zerolag.agents.models import (
    ENVS,
    NativeConversation,
    NativeFeedback,
    NativeMemory,
    NativeRun,
)
from zerolag.builder.models import Project


async def _project(app) -> str:
    async with app.state.sessionmaker() as db:
        user = User(email="o@x.io", password_hash="x")
        db.add(user)
        await db.flush()
        project = Project(owner_id=user.id, title="t", prompt="p")
        db.add(project)
        await db.commit()
        return project.id


def _run(project_id: str, env="deployed", session="", id="run_1") -> NativeRun:
    return NativeRun(
        project_id=project_id,
        env=env,
        session=session,
        id=id,
        status="succeeded",
        input_json="{}",
        runtime_version="1",
    )


def _rows(project_id: str, env="deployed", session="") -> list:
    scope = {"project_id": project_id, "env": env, "session": session}
    return [
        _run(project_id, env, session),
        NativeConversation(**scope, id="c1", user_id="u"),
        NativeMemory(**scope, id="m1", user_id="u", text="likes tea", status="active"),
        NativeFeedback(**scope, id="f1", run_id="run_1", user_key="u", rating="up"),
    ]


async def test_native_tables_round_trip(app) -> None:
    pid = await _project(app)
    async with app.state.sessionmaker() as db:
        db.add_all(_rows(pid))
        await db.commit()
    async with app.state.sessionmaker() as db:
        run = (await db.execute(select(NativeRun))).scalar_one()
        assert run.seq and run.created_at and run.output is None
        assert (await db.execute(select(NativeConversation))).scalar_one().user_id == "u"
        assert (await db.execute(select(NativeMemory))).scalar_one().text == "likes tea"
        fb = (await db.execute(select(NativeFeedback))).scalar_one()
        assert fb.status == "received" and fb.rating == "up"
    assert ENVS == ("deployed", "preview", "check")


async def test_scope_unique(app) -> None:
    pid = await _project(app)
    async with app.state.sessionmaker() as db:
        db.add(_run(pid))
        await db.commit()
    async with app.state.sessionmaker() as db:
        db.add_all([_run(pid, env="preview", session="s1"), _run(pid, id="run_2")])
        await db.commit()
    async with app.state.sessionmaker() as db:
        db.add(_run(pid))
        with pytest.raises(IntegrityError):
            await db.commit()


async def test_env_is_checked(app) -> None:
    pid = await _project(app)
    async with app.state.sessionmaker() as db:
        db.add(_run(pid, env="other"))
        with pytest.raises(IntegrityError):
            await db.commit()


async def test_rows_go_with_the_project(app) -> None:
    pid = await _project(app)
    async with app.state.sessionmaker() as db:
        db.add_all(_rows(pid))
        await db.commit()
    async with app.state.sessionmaker() as db:
        await db.delete(await db.get(Project, pid))
        await db.commit()
    async with app.state.sessionmaker() as db:
        for model in (NativeRun, NativeConversation, NativeMemory, NativeFeedback):
            assert (await db.execute(select(func.count()).select_from(model))).scalar_one() == 0
