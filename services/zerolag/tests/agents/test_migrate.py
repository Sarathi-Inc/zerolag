"""Moving every agent still outside Zerolag: one run row per admin action, one move row per
agent it handled. A container agent is redeployed with its own deployed build and keeps its
key; a native agent's owed copy is finished; an undeployed agent's volume is copied and it
stays undeployed. Busy, unmovable and unreadable agents stay where they are (Review Focus
1-3, 5)."""

import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, func, select
from test_runtime_deploy import bearer, ready_project, runtime, settle_all

from agents.legacy_agents import counts, image_of, legacy_agent, runs_db
from agents.migrate_helpers import finished, moves_of
from agents.native_helpers import _close_native, public_client, settings  # noqa: F401 (fixtures)
from agents.task.legacy_tasks import legacy_task_agent
from zerolag.accounts.models import User
from zerolag.agents import migrate
from zerolag.agents.models import AgentMove, AgentMoveRun
from zerolag.agents.scope import AgentScope, is_native
from zerolag.assistant.runtime import seal
from zerolag.builder.models import PrdVersion, Project
from zerolag.generate.models import Build, BuildFile
from zerolag.ids import new_id
from zerolag.proxy.tokens import hash_token
from zerolag.runtime import deploy
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable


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


# --- the move run ---------------------------------------------------------------------------
# (agents deployed as containers before they moved inside Zerolag: `legacy_agents`)


ALL_COPIED = {"runs": 3, "conversations": 1, "memories": 3, "feedback": 1, "tasks": 0}


@pytest.fixture(autouse=True)
async def _settled(app):
    yield
    await settle_all(app)


async def move(app, user_id: str, project_id: str | None = None) -> list[AgentMove]:
    """Run a move to its end: its moves."""
    run_id = await migrate.start_move(app, user_id, project_id)
    run = await finished(app, run_id)
    assert run.status == "done" and run.finished_at is not None
    return await moves_of(app, run_id)


async def set_runtime(app, pid: str, **values) -> None:
    async with app.state.sessionmaker() as db:
        rt = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        for k, v in values.items():
            setattr(rt, k, v)
        await db.commit()


def counted(m: AgentMove) -> dict[str, int]:
    return {k: v for k, v in m.counts.items() if k != "interrupted"}


async def copy_owed_agent(app, fake_target, slug: str = "refund-helper") -> dict:
    """Served inside Zerolag, its container gone, its history still on its volume."""
    a = await legacy_agent(app, fake_target, runs_db(), slug=slug)
    await set_runtime(app, a["pid"], deployed_container=AgentScope(a["pid"], "deployed").name())
    del fake_target.containers[a["name"]]
    fake_target.images[image_of(a)] = {}
    return a


async def volume_agent(app, fake_target, slug: str = "refund-helper") -> dict:
    """Undeployed as a container: its container removed, its volume left."""
    a = await legacy_agent(app, fake_target, runs_db(), slug=slug)
    await set_runtime(app, a["pid"], deployed_container=None, deployed_status="stopped")
    del fake_target.containers[a["name"]]
    fake_target.images[image_of(a)] = {}
    return a


async def test_pending_lists_the_three_groups(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db(), slug="in-a-container")
    b = await copy_owed_agent(app, fake_target, slug="copy-owed")
    c = await volume_agent(app, fake_target, slug="on-a-volume")
    t = await legacy_task_agent(app, fake_target, None)  # a task agent in its container
    done = await legacy_agent(app, fake_target, runs_db(), slug="moved-already")
    await set_runtime(
        app,
        done["pid"],
        deployed_container=AgentScope(done["pid"], "deployed").name(),
        legacy_copied_at=datetime.now(UTC),
    )
    await ready_project(app, a["owner"])  # never deployed
    listed = await migrate.pending(app)
    assert {(p.project_id, p.slug, p.group, p.kind) for p in listed} == {
        (a["pid"], "in-a-container", "container", "runs"),
        (t["pid"], "refund-helper", "container", "tasks"),
        (b["pid"], "copy-owed", "copy_owed", "runs"),
        (c["pid"], "on-a-volume", "volume", "runs"),
    }
    assert [p.group for p in listed] == ["container", "container", "copy_owed", "volume"]
    assert all(p.name for p in listed)
    for x in (a, b, c, t, done):
        await x["c"].aclose()


async def test_move_moves_a_container_agent_and_keeps_its_key(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    pid = a["pid"]
    [m] = await move(app, a["owner"])
    assert (m.project_id, m.group, m.outcome, m.reason) == (pid, "container", "moved", None)
    assert counted(m) == ALL_COPIED
    assert m.finished_at is not None and m.started_at <= m.finished_at
    rt = await runtime(app, pid)
    assert rt.deployed_container == AgentScope(pid, "deployed").name()
    assert rt.deployed_status == "running" and rt.legacy_copied_at is not None
    assert rt.agent_key_hash == hash_token(a["key"])
    assert a["name"] not in fake_target.containers and a["volume"] in fake_target.volumes
    assert await counts(app, pid) == {"runs": 3, "conversations": 1, "memories": 3, "feedback": 1}
    async with public_client(app) as pub:
        listed = await pub.get(
            "/agents/refund-helper/v1/runs?allUsers=true", headers=bearer(a["key"])
        )
        mem = await pub.get("/agents/refund-helper/v1/users/alice/memory", headers=bearer(a["key"]))
    assert listed.status_code == 200, listed.text
    assert [x["id"] for x in listed.json()["runs"]] == ["run_b1", "run_a2", "run_a1"]
    assert [x["text"] for x in mem.json()["memories"]] == ["Prefers email"]
    await a["c"].aclose()


async def test_move_keeps_the_deployed_build_not_the_latest(app, fake_target, monkeypatch):
    a = await legacy_agent(app, fake_target, runs_db())
    pid = a["pid"]
    async with app.state.sessionmaker() as db:
        old = await db.get(Build, a["build_id"])
        newer = Build(project_id=pid, owner_id=a["owner"], prd_version=1, status="ready")
        db.add(newer)
        await db.flush()
        files = await db.scalars(select(BuildFile).where(BuildFile.build_id == old.id))
        db.add_all(BuildFile(build_id=newer.id, path=f.path, content=f.content) for f in files)
        await db.commit()
        newer_id = newer.id
    calls = []
    real = deploy._start_deploy

    async def spy(*args, **kwargs):
        calls.append({k: v for k, v in kwargs.items() if k != "task_out"})
        return await real(*args, **kwargs)

    monkeypatch.setattr(deploy, "_start_deploy", spy)
    [m] = await move(app, a["owner"])
    assert m.outcome == "moved"
    rt = await runtime(app, pid)
    assert rt.deployed_build_id == a["build_id"] != newer_id
    assert is_native(rt.deployed_container)
    # the key is kept, the build is the deployed one, and the history names the owner
    assert calls == [{"rotate_key": False, "build_id": a["build_id"], "actor": "owner"}]
    await a["c"].aclose()


async def test_move_copies_a_failed_agents_history_and_keeps_its_key(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    pid = a["pid"]
    await fake_target.stop(a["name"])  # exited; kept so its address answers 503
    await set_runtime(app, pid, deployed_status="failed", last_error="The agent stopped.")
    [m] = await move(app, a["owner"])
    assert m.outcome == "moved" and counted(m) == ALL_COPIED
    rt = await runtime(app, pid)
    assert rt.deployed_status == "running" and is_native(rt.deployed_container)
    assert rt.agent_key_hash == hash_token(a["key"])
    async with public_client(app) as pub:
        listed = await pub.get(
            "/agents/refund-helper/v1/runs?allUsers=true", headers=bearer(a["key"])
        )
    assert listed.status_code == 200 and len(listed.json()["runs"]) == 3
    await a["c"].aclose()


async def test_move_skips_a_version_that_cant_run_inside_zerolag(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    pid = a["pid"]
    async with app.state.sessionmaker() as db:
        await db.execute(delete(BuildFile).where(BuildFile.build_id == a["build_id"]))
        await db.commit()
    app.state.__dict__.pop("agent_configs", None)
    [m] = await move(app, a["owner"])
    assert (m.outcome, m.reason) == ("skipped", migrate.CANT_RUN)
    assert migrate.CANT_RUN == (
        "This version can't run inside Zerolag. Open the agent and deploy a newer version."
    )
    rt = await runtime(app, pid)
    assert rt.deployed_container == a["name"] and rt.deployed_status == "running"
    assert rt.legacy_copied_at is None
    assert await fake_target.status(a["name"]) == "running"  # still serving
    assert [p.project_id for p in await migrate.pending(app)] == [pid]
    await a["c"].aclose()


async def test_an_agent_mid_deploy_is_skipped_busy(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    pid = a["pid"]
    in_flight = asyncio.get_running_loop().create_future()
    app.state.deploys[pid] = in_flight
    try:
        [m] = await move(app, a["owner"])
    finally:
        app.state.deploys.pop(pid)
        in_flight.cancel()
    assert (m.outcome, m.reason) == ("skipped", migrate.BUSY)
    assert migrate.BUSY == "Someone is deploying this agent; move it again in a minute."
    assert (await runtime(app, pid)).deployed_container == a["name"]
    assert await counts(app, pid) == {"runs": 0, "conversations": 0, "memories": 0, "feedback": 0}
    await set_runtime(app, pid, deployed_status="deploying")  # recorded as deploying: busy too
    [m] = await move(app, a["owner"])
    assert (m.outcome, m.reason) == ("skipped", migrate.BUSY)
    await a["c"].aclose()


async def test_unreadable_history_fails_and_the_container_keeps_serving(app, fake_target):
    a = await legacy_agent(app, fake_target, None)  # no runs.db in it
    pid = a["pid"]
    [m] = await move(app, a["owner"])
    assert (m.outcome, m.reason) == ("failed", migrate.UNREADABLE)
    assert migrate.UNREADABLE == "Its history couldn't be read, so it stays where it is."
    rt = await runtime(app, pid)
    assert rt.deployed_container == a["name"] and rt.deployed_status == "running"
    assert rt.agent_key_hash == hash_token(a["key"]) and rt.legacy_copied_at is None
    assert await fake_target.status(a["name"]) == "running"
    await a["c"].aclose()


async def test_copy_owed_agent_is_finished(app, fake_target):
    a = await copy_owed_agent(app, fake_target)
    [m] = await move(app, a["owner"])
    assert (m.group, m.outcome) == ("copy_owed", "moved") and counted(m) == ALL_COPIED
    rt = await runtime(app, a["pid"])
    assert rt.legacy_copied_at is not None and is_native(rt.deployed_container)
    assert await migrate.pending(app) == []
    await a["c"].aclose()


async def test_undeployed_agent_volume_is_copied_and_it_stays_undeployed(app, fake_target):
    a = await volume_agent(app, fake_target)
    [m] = await move(app, a["owner"])
    assert (m.group, m.outcome) == ("volume", "moved") and counted(m) == ALL_COPIED
    rt = await runtime(app, a["pid"])
    assert rt.deployed_status == "stopped" and rt.deployed_container is None
    assert rt.legacy_copied_at is not None
    assert await counts(app, a["pid"]) == {
        "runs": 3,
        "conversations": 1,
        "memories": 3,
        "feedback": 1,
    }
    assert fake_target.containers == {}
    await a["c"].aclose()


async def test_undeployed_agent_without_a_volume_is_nothing(app, fake_target):
    a = await volume_agent(app, fake_target)
    del fake_target.volumes[a["volume"]]
    b = await volume_agent(app, fake_target, slug="empty-volume")
    del fake_target.volume_files[b["volume"]]  # a volume without the file
    got = {m.project_id: m for m in await move(app, a["owner"])}
    for x in (a, b):
        assert (got[x["pid"]].outcome, got[x["pid"]].reason) == ("nothing", None)
        rt = await runtime(app, x["pid"])
        assert rt.legacy_copied_at is not None and rt.deployed_status == "stopped"
        await x["c"].aclose()
    assert await migrate.pending(app) == []


async def test_running_move_twice_copies_nothing_twice(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    b = await volume_agent(app, fake_target, slug="on-a-volume")
    first = await move(app, a["owner"])
    assert sorted(m.outcome for m in first) == ["moved", "moved"]
    assert await migrate.pending(app) == []
    before = {x["pid"]: await counts(app, x["pid"]) for x in (a, b)}
    assert await move(app, a["owner"]) == []
    assert {x["pid"]: await counts(app, x["pid"]) for x in (a, b)} == before
    for x in (a, b):
        await x["c"].aclose()


async def test_a_second_move_run_is_refused_while_one_runs(app, fake_target, monkeypatch):
    a = await legacy_agent(app, fake_target, runs_db())
    go = asyncio.Event()
    real = migrate._move_one

    async def held(*args):
        await go.wait()
        await real(*args)

    monkeypatch.setattr(migrate, "_move_one", held)
    run_id = await migrate.start_move(app, a["owner"])
    with pytest.raises(migrate.MoveRunning) as refused:
        await migrate.start_move(app, a["owner"])
    assert str(refused.value) == migrate.RUNNING == "A move is already running."
    with pytest.raises(migrate.MoveRunning):
        await migrate.start_move(app, a["owner"], a["pid"])
    go.set()
    run = await finished(app, run_id)
    assert run.status == "done" and run.counts == {"moved": 1}
    [m] = await moves_of(app, run_id)
    assert m.outcome == "moved"
    assert await migrate.pending(app) == []
    await a["c"].aclose()


async def test_move_one_agent_moves_only_that_agent(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db(), slug="first-agent")
    b = await legacy_agent(app, fake_target, runs_db(), slug="second-agent")
    run_id = await migrate.start_move(app, a["owner"], a["pid"])
    run = await finished(app, run_id)
    assert run.project_id == a["pid"] and run.kind == "move"
    [m] = await moves_of(app, run_id)
    assert (m.project_id, m.outcome) == (a["pid"], "moved")
    assert is_native((await runtime(app, a["pid"])).deployed_container)
    assert (await runtime(app, b["pid"])).deployed_container == b["name"]
    assert await fake_target.status(b["name"]) == "running"
    assert [p.project_id for p in await migrate.pending(app)] == [b["pid"]]
    for x in (a, b):
        await x["c"].aclose()


async def test_move_one_refuses_an_agent_not_pending(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    await move(app, a["owner"], a["pid"])
    never, _ = await ready_project(app, a["owner"])
    for pid in (a["pid"], never):
        with pytest.raises(migrate.NotPending):
            await migrate.start_move(app, a["owner"], pid)
    assert getattr(app.state, "agent_move_run", None) is None  # a refusal holds nothing
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(AgentMoveRun)) == 1
    await a["c"].aclose()


async def test_a_run_cut_short_by_a_restart_is_marked_and_the_next_run_finishes(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db(), slug="first-agent")
    b = await legacy_agent(app, fake_target, runs_db(), slug="second-agent")
    await move(app, a["owner"], a["pid"])  # moved before the restart
    async with app.state.sessionmaker() as db:
        cut = AgentMoveRun(kind="move", started_by=a["owner"], status="running")
        db.add(cut)
        await db.commit()
        cut_id = cut.id
    app.state.agent_move_run = cut_id  # the process that ran it is gone
    async with app.router.lifespan_context(app):  # the API starts again
        pass
    async with app.state.sessionmaker() as db:
        cut = await db.get(AgentMoveRun, cut_id)
        assert cut.status == "interrupted" and cut.finished_at is not None
    assert app.state.agent_move_run is None
    [m] = await move(app, a["owner"])
    assert (m.project_id, m.outcome) == (b["pid"], "moved")
    assert is_native((await runtime(app, a["pid"])).deployed_container)  # stays moved
    assert await migrate.pending(app) == []
    for x in (a, b):
        await x["c"].aclose()


# --- tidy ---------------------------------------------------------------------------------


async def tidy(app, user_id: str) -> tuple[AgentMoveRun, list[AgentMove]]:
    run_id = await migrate.start_tidy(app, user_id)
    run = await finished(app, run_id)
    assert run.kind == "tidy" and run.status == "done" and run.finished_at is not None
    return run, await moves_of(app, run_id)


async def another_build(app, a: dict) -> str:
    async with app.state.sessionmaker() as db:
        b = Build(project_id=a["pid"], owner_id=a["owner"], prd_version=1, status="build_failed")
        db.add(b)
        await db.commit()
        return b.id


async def moved_agent(app, fake_target, slug: str = "refund-helper") -> dict:
    """A container agent that has been moved: its volume and images are still there."""
    a = await legacy_agent(app, fake_target, runs_db(), slug=slug)
    [m] = await move(app, a["owner"], a["pid"])
    assert m.outcome == "moved"
    a["other_build"] = await another_build(app, a)
    for build in (a["build_id"], a["other_build"]):
        fake_target.images[f"zerolag-agent/{slug}:{build}"] = {}
    return a


async def test_tidy_removes_a_moved_agents_volume_and_images(app, fake_target):
    a = await moved_agent(app, fake_target)
    assert a["volume"] in fake_target.volumes
    run, [m] = await tidy(app, a["owner"])
    assert (m.project_id, m.group, m.outcome, m.reason) == (a["pid"], "tidy", "tidied", None)
    assert m.counts == {"volumes": 1, "images": 2}
    assert a["volume"] not in fake_target.volumes
    assert not [t for t in fake_target.images if t.startswith("zerolag-agent/refund-helper:")]
    assert run.counts == {"try_volumes": 0, "orphan_containers": 0}
    rt = await runtime(app, a["pid"])  # the agent itself is untouched
    assert is_native(rt.deployed_container) and rt.deployed_status == "running"
    assert await counts(app, a["pid"]) == {
        "runs": 3, "conversations": 1, "memories": 3, "feedback": 1,
    }  # fmt: skip
    await a["c"].aclose()


async def test_tidy_leaves_an_agent_whose_move_is_not_complete(app, fake_target):
    owed = await copy_owed_agent(app, fake_target, slug="copy-owed")  # copy still owed
    onbox = await legacy_agent(app, fake_target, runs_db(), slug="in-a-container")
    fake_target.images[image_of(onbox)] = {}
    fake_target.images[image_of(owed)] = {}
    fake_target.volumes[owed["volume"]] = fake_target.volumes.get(owed["volume"], {})
    run, moves = await tidy(app, onbox["owner"])
    assert moves == [] and run.counts == {"try_volumes": 0, "orphan_containers": 0}
    for x in (owed, onbox):
        assert x["volume"] in fake_target.volumes and image_of(x) in fake_target.images
    assert onbox["name"] in fake_target.containers  # a container-served agent keeps it
    assert await fake_target.status(onbox["name"]) == "running"
    for x in (owed, onbox):
        await x["c"].aclose()


async def test_tidy_never_removes_a_volume_labelled_for_another_project(app, fake_target):
    a = await moved_agent(app, fake_target)
    fake_target.volumes[a["volume"]] = {**fake_target.volumes[a["volume"]]} | {
        "zerolag.project": "prj_someone_else"
    }
    _, [m] = await tidy(app, a["owner"])
    assert (m.outcome, m.reason) == ("failed", migrate.NOT_YOURS)
    assert migrate.NOT_YOURS == "Its old storage belongs to another agent, so it was left alone."
    assert a["volume"] in fake_target.volumes
    await a["c"].aclose()


async def test_tidy_removes_try_volumes(app, fake_target):
    a = await moved_agent(app, fake_target)
    await fake_target.run(
        "zl-preview-x", "img", {}, {"zerolag.owner": a["owner"], "zerolag.project": a["pid"]},
        "preview", {"zl-pdata-x": "/agent/data"},
    )  # fmt: skip
    await fake_target.run(
        "zl-deployed-ghost", "img", {}, {"zerolag.owner": a["owner"], "zerolag.project": "p"},
        "deployed", {"zl-data-ghost": "/agent/data"},
    )  # fmt: skip
    assert "zl-pdata-x" in fake_target.volumes
    run, _ = await tidy(app, a["owner"])
    assert run.counts == {"try_volumes": 1, "orphan_containers": 1}
    assert "zl-pdata-x" not in fake_target.volumes
    assert "zl-deployed-ghost" not in fake_target.containers
    assert "zl-preview-x" in fake_target.containers  # a preview container isn't an orphan
    await a["c"].aclose()


async def test_tidy_twice_removes_nothing_more(app, fake_target):
    a = await moved_agent(app, fake_target)
    await tidy(app, a["owner"])
    removed = list(fake_target.volumes_removed)
    run, moves = await tidy(app, a["owner"])
    assert moves == [] and run.counts == {"try_volumes": 0, "orphan_containers": 0}
    assert fake_target.volumes_removed == removed
    await a["c"].aclose()


async def test_tidy_and_move_refuse_each_other(app, fake_target, monkeypatch):
    a = await legacy_agent(app, fake_target, runs_db())
    go = asyncio.Event()
    real_one, real_tidy = migrate._move_one, migrate._tidy_one

    async def held_move(*args):
        await go.wait()
        await real_one(*args)

    async def held_tidy(*args):
        await go.wait()
        await real_tidy(*args)

    monkeypatch.setattr(migrate, "_move_one", held_move)
    run_id = await migrate.start_move(app, a["owner"])
    with pytest.raises(migrate.MoveRunning):
        await migrate.start_tidy(app, a["owner"])
    go.set()
    await finished(app, run_id)
    go.clear()
    monkeypatch.setattr(migrate, "_move_one", real_one)
    b = await moved_agent(app, fake_target, slug="second-agent")
    monkeypatch.setattr(migrate, "_tidy_one", held_tidy)
    tidy_id = await migrate.start_tidy(app, a["owner"])
    with pytest.raises(migrate.MoveRunning):
        await migrate.start_move(app, a["owner"])
    go.set()
    await finished(app, tidy_id)
    for x in (a, b):
        await x["c"].aclose()


async def test_a_failed_deploy_leaves_the_agent_on_its_container(app, fake_target, monkeypatch):
    a = await legacy_agent(app, fake_target, runs_db())

    async def broken(*args, **kwargs):
        raise ValueError("no")

    monkeypatch.setattr(deploy, "_start_deploy", broken)
    [m] = await move(app, a["owner"])
    assert (m.outcome, m.reason) == ("failed", migrate.STAYS)
    assert migrate.STAYS == "The move didn't finish, so it stays where it is. Try moving it again."
    rt = await runtime(app, a["pid"])
    assert rt.deployed_container == a["name"] and await fake_target.status(a["name"]) == "running"
    await a["c"].aclose()


async def test_a_fast_background_failure_still_records_unreadable(app, fake_target, monkeypatch):
    a = await legacy_agent(app, fake_target, runs_db())

    async def quick_failure(app_, pid, rotate_key, ready, *rest):
        ready.set_result((None, None, None))  # the quick part answers, then fails at once
        raise RuntimeUnavailable

    monkeypatch.setattr(deploy, "_deploy", quick_failure)
    [m] = await move(app, a["owner"])
    assert (m.outcome, m.reason) == ("failed", migrate.UNREADABLE)
    await a["c"].aclose()


async def test_tidy_carries_on_past_one_docker_error_and_counts_only_removals(
    app, fake_target, monkeypatch
):
    a = await moved_agent(app, fake_target)
    for n in ("a", "b"):
        await fake_target.run(
            f"zl-preview-{n}", "img", {}, {"zerolag.owner": a["owner"], "zerolag.project": a["pid"]},
            "preview", {f"zl-pdata-{n}": "/agent/data"},
        )  # fmt: skip
    real_volume = fake_target.remove_volume

    async def bad_volume(name):
        if name == "zl-pdata-a":
            raise RuntimeError("secret detail")
        await real_volume(name)

    async def bad_orphans(role, keep):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(fake_target, "remove_volume", bad_volume)
    monkeypatch.setattr(fake_target, "remove_orphans", bad_orphans)
    run, _ = await tidy(app, a["owner"])
    assert run.counts == {"try_volumes": 1, "orphan_containers": 0}
    assert "zl-pdata-b" not in fake_target.volumes and "zl-pdata-a" in fake_target.volumes


async def test_tidy_removes_orphan_containers_before_images(app, fake_target, monkeypatch):
    a = await moved_agent(app, fake_target)
    await fake_target.run(
        "zl-deployed-ghost", "img", {}, {"zerolag.owner": a["owner"], "zerolag.project": "p"},
        "deployed", {"zl-data-ghost": "/agent/data"},
    )  # fmt: skip
    order: list[str] = []
    real_orphans, real_image = fake_target.remove_orphans, fake_target.remove_image

    async def orphans(role, keep):
        order.append("orphans")
        return await real_orphans(role, keep)

    async def image(tag):
        order.append("image")
        return await real_image(tag)

    monkeypatch.setattr(fake_target, "remove_orphans", orphans)
    monkeypatch.setattr(fake_target, "remove_image", image)
    await tidy(app, a["owner"])
    assert order[0] == "orphans" and "image" in order


# --- final review fixes ----------------------------------------------------------------------


async def gone_agent(app, fake_target, slug: str = "refund-helper") -> dict:
    """Served by a container that no longer exists: its history is on its volume only."""
    a = await legacy_agent(app, fake_target, runs_db(), slug=slug)
    del fake_target.containers[a["name"]]
    fake_target.images[image_of(a)] = {}
    return a


async def test_a_gone_container_moves_with_its_sealed_key(app, fake_target):
    a = await gone_agent(app, fake_target)
    pid = a["pid"]
    [m] = await move(app, a["owner"])
    assert (m.group, m.outcome, m.reason) == ("container", "moved", None)
    assert counted(m) == ALL_COPIED
    rt = await runtime(app, pid)
    assert is_native(rt.deployed_container) and rt.deployed_status == "running"
    assert rt.agent_key_hash == hash_token(a["key"])  # the old key, not a new one
    async with public_client(app) as pub:
        listed = await pub.get(
            "/agents/refund-helper/v1/runs?allUsers=true", headers=bearer(a["key"])
        )
    assert listed.status_code == 200, listed.text
    assert len(listed.json()["runs"]) == 3
    await a["c"].aclose()


async def test_a_gone_container_without_a_sealed_key_is_skipped(app, fake_target, monkeypatch):
    a = await gone_agent(app, fake_target)
    pid = a["pid"]
    await set_runtime(app, pid, agent_key_sealed=None)
    before = await runtime(app, pid)
    calls = []
    real = deploy._start_deploy

    async def spy(*args, **kwargs):
        calls.append(args)
        return await real(*args, **kwargs)

    monkeypatch.setattr(deploy, "_start_deploy", spy)
    [m] = await move(app, a["owner"])
    assert (m.outcome, m.reason) == ("skipped", migrate.GONE)
    assert migrate.GONE == (
        "Its container is gone and its key or webhook secret can't be read. Deploy it from the "
        "agent's page instead."
    )
    assert calls == []  # nothing deployed
    rt = await runtime(app, pid)
    assert (rt.deployed_container, rt.deployed_status, rt.agent_key_hash) == (
        before.deployed_container,
        before.deployed_status,
        before.agent_key_hash,
    )
    assert rt.legacy_copied_at is None
    assert await counts(app, pid) == {"runs": 0, "conversations": 0, "memories": 0, "feedback": 0}
    await a["c"].aclose()


async def test_a_sealed_key_that_doesnt_match_is_not_kept(app, fake_target):
    a = await gone_agent(app, fake_target)
    await set_runtime(app, a["pid"], agent_key_sealed=seal("zla_someone_else", app.state.settings))
    [m] = await move(app, a["owner"])
    assert (m.outcome, m.reason) == ("skipped", migrate.GONE)
    await a["c"].aclose()


async def test_a_move_that_had_to_make_a_new_key_is_not_moved(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    fake_target.containers[a["name"]].env["AGENT_API_KEY"] = "zla_not_the_recorded_one"
    [m] = await move(app, a["owner"])
    assert (m.outcome, m.reason) == ("failed", migrate.NEW_KEY)
    assert migrate.NEW_KEY == (
        "It was moved, but its old key couldn't be kept. Open the agent, rotate its key and give "
        "the new one to the apps that use it."
    )
    assert is_native((await runtime(app, a["pid"])).deployed_container)
    await a["c"].aclose()


async def test_a_build_that_wouldnt_deploy_natively_is_skipped(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    async with app.state.sessionmaker() as db:
        prd = await db.scalar(select(PrdVersion).where(PrdVersion.project_id == a["pid"]))
        prd.data = {**prd.data, "template": "container-only"}
        await db.commit()
    [m] = await move(app, a["owner"])
    assert (m.outcome, m.reason) == ("skipped", migrate.CANT_RUN)
    rt = await runtime(app, a["pid"])
    assert rt.deployed_container == a["name"] and await fake_target.status(a["name"]) == "running"
    await a["c"].aclose()


async def test_a_shutdown_mid_move_starts_no_further_agent(app, fake_target, monkeypatch):
    a = await legacy_agent(app, fake_target, runs_db(), slug="first-agent")
    b = await legacy_agent(app, fake_target, runs_db(), slug="second-agent")
    gate, reached = asyncio.Event(), asyncio.Event()
    started: list[str] = []

    async def held(app_, plan):
        started.append(plan.project_id)
        reached.set()
        await gate.wait()

    monkeypatch.setattr(deploy, "_finish", held)
    tasks: list[asyncio.Task] = []
    monkeypatch.setattr(
        migrate.jobs, "run_detached", lambda coro: tasks.append(asyncio.ensure_future(coro))
    )
    try:
        run_id = await migrate.start_move(app, a["owner"])
        await asyncio.wait_for(reached.wait(), 10)
        await asyncio.sleep(0.3)  # the run is waiting for the deploy now
        [job] = tasks
        job.cancel()  # the lifespan's jobs.shutdown()
        await asyncio.wait({job}, timeout=5)  # never cancels it again
        assert job.done() and job.cancelled()  # the cancel went on up
        assert len(started) == 1  # no further agent was started
        async with app.state.sessionmaker() as db:
            run = await db.get(AgentMoveRun, run_id)
            assert run.status == "interrupted" and run.finished_at is not None
        assert await moves_of(app, run_id) == []  # nothing misleading for the one in flight
        assert app.state.agent_move_run is None
    finally:
        gate.set()  # the held deploy ends, whatever happened
        for job in tasks:
            job.cancel()
    for x in (a, b):
        await x["c"].aclose()


async def test_tidy_keeps_the_container_of_an_agent_whose_copy_is_owed(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    await set_runtime(app, a["pid"], deployed_container=AgentScope(a["pid"], "deployed").name())
    await fake_target.stop(a["name"])  # served inside Zerolag; its old container waits
    run, _ = await tidy(app, a["owner"])
    assert run.counts["orphan_containers"] == 0
    assert a["name"] in fake_target.containers
    await a["c"].aclose()


async def test_tidy_carries_on_past_an_image_it_cant_remove(app, fake_target, monkeypatch, caplog):
    a = await moved_agent(app, fake_target)
    stuck = f"zerolag-agent/refund-helper:{a['build_id']}"
    real = fake_target.remove_image

    async def remove_image(tag):
        if tag == stuck:
            raise RuntimeError("409 Conflict: image is being used by stopped container abc")
        return await real(tag)

    monkeypatch.setattr(fake_target, "remove_image", remove_image)
    _, [m] = await tidy(app, a["owner"])
    assert (m.outcome, m.reason) == ("failed", migrate.TIDY_FAILED)
    assert m.counts == {"volumes": 1, "images": 1}
    assert stuck in fake_target.images
    assert f"zerolag-agent/refund-helper:{a['other_build']}" not in fake_target.images
    assert "stopped container abc" not in caplog.text and stuck in caplog.text
    await a["c"].aclose()


async def test_an_unroled_volume_is_moved_and_tidied_only_for_its_own_project(app, fake_target):
    """The oldest agents' volumes carry owner and project labels but no role label."""
    a = await volume_agent(app, fake_target)
    fake_target.volumes[a["volume"]] = {
        "zerolag.managed": "true",
        "zerolag.owner": a["owner"],
        "zerolag.project": a["pid"],
    }
    [m] = await move(app, a["owner"])
    assert (m.outcome, counted(m)) == ("moved", ALL_COPIED)
    other = await volume_agent(app, fake_target, slug="not-yours")
    fake_target.volumes[other["volume"]] = {
        "zerolag.managed": "true",
        "zerolag.owner": other["owner"],
        "zerolag.project": "prj_someone_else",
    }
    await set_runtime(app, other["pid"], legacy_copied_at=datetime.now(UTC))
    _, moves = await tidy(app, a["owner"])
    got = {x.project_id: (x.outcome, x.reason) for x in moves}
    assert got[a["pid"]] == ("tidied", None) and a["volume"] not in fake_target.volumes
    assert got[other["pid"]] == ("failed", migrate.NOT_YOURS)
    assert other["volume"] in fake_target.volumes
    for x in (a, other):
        await x["c"].aclose()
