"""The move record: one run row per admin action, one move row per agent it handled."""

from sqlalchemy import func, select

from zerolag.accounts.models import User
from zerolag.agents.models import AgentMove, AgentMoveRun
from zerolag.builder.models import Project
from zerolag.ids import new_id


async def _seed(app) -> tuple[str, str, str]:
    async with app.state.sessionmaker() as db:
        user = User(email="o@x.io", password_hash="x")
        db.add(user)
        await db.flush()
        project = Project(owner_id=user.id, title="t", prompt="p")
        db.add(project)
        await db.flush()
        run = AgentMoveRun(started_by=user.id, kind="move", status="running")
        db.add(run)
        await db.flush()
        db.add(
            AgentMove(
                run_id=run.id,
                project_id=project.id,
                group="container",
                outcome="moved",
                counts={"runs": 3},
            )
        )
        await db.commit()
        return user.id, project.id, run.id


async def _moves(app) -> int:
    async with app.state.sessionmaker() as db:
        return await db.scalar(select(func.count()).select_from(AgentMove))


async def test_agent_moves_tables_exist_and_cascade(app) -> None:
    _, pid, rid = await _seed(app)
    assert rid.startswith("amr_")
    async with app.state.sessionmaker() as db:
        run = await db.get(AgentMoveRun, rid)
        assert run.counts == {} and run.project_id is None and run.finished_at is None
        move = await db.scalar(select(AgentMove))
        assert move.id.startswith("amv_") and move.reason is None
        assert move.counts == {"runs": 3}
    # deleting the project deletes its move, not the run
    async with app.state.sessionmaker() as db:
        await db.delete(await db.get(Project, pid))
        await db.commit()
    assert await _moves(app) == 0
    async with app.state.sessionmaker() as db:
        assert await db.get(AgentMoveRun, rid) is not None


async def test_run_deletion_deletes_its_moves_and_project_delete_keeps_the_run(app) -> None:
    uid, pid, rid = await _seed(app)
    async with app.state.sessionmaker() as db:
        db.add(AgentMoveRun(id=new_id("amr"), started_by=uid, kind="tidy", project_id=pid))
        await db.commit()
    async with app.state.sessionmaker() as db:
        await db.delete(await db.get(AgentMoveRun, rid))
        await db.commit()
    assert await _moves(app) == 0
    async with app.state.sessionmaker() as db:
        await db.delete(await db.get(Project, pid))
        await db.commit()
        left = await db.scalar(select(AgentMoveRun).where(AgentMoveRun.kind == "tidy"))
        assert left is not None and left.project_id is None
