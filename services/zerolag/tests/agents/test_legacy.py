"""Moving a container agent inside Zerolag: on its first native redeploy, the run history,
conversations, memories and feedback in its container's SQLite file are copied into the
deployed scope (ids and timestamps kept), the same key keeps working, and the old container
goes (its volume stays). A container that can't be read fails the deploy and leaves the agent
as it was (Review Focus 1)."""

# ruff: noqa: F401

import json
import secrets
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select
from test_generate_runner import Upstream
from test_runtime_deploy import (
    agent_tokens,
    bearer,
    login,
    ready_project,
    runtime,
    settle_all,
)

from agents.native_helpers import _close_native, public_client, settings
from zerolag.agents import legacy
from zerolag.agents.models import NativeConversation, NativeFeedback, NativeMemory, NativeRun
from zerolag.agents.scope import AgentScope
from zerolag.assistant.runtime import seal
from zerolag.proxy.tokens import hash_token, issue_token
from zerolag.runtime import deploy
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import FakeTarget

NAME = "zl-deployed-refund-helper"
VOLUME = "zl-data-refund-helper"
DB_PATH = "/agent/data/runs.db"
MOVE_FAILED = "This agent's history couldn't be moved yet. Try again later."

# The skeleton's SQLite schema (templates/chat/skeleton/app/{store,runs,memory,feedback}.py),
# as SQLAlchemy's create_all makes it.
SCHEMA = """
CREATE TABLE runs (
    seq INTEGER NOT NULL PRIMARY KEY, id VARCHAR(40) NOT NULL UNIQUE,
    created_at DATETIME NOT NULL, status VARCHAR(16) NOT NULL, input JSON NOT NULL,
    output TEXT, model VARCHAR(200) NOT NULL, input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL, latency_ms INTEGER NOT NULL, error TEXT,
    conversation_id VARCHAR(200), user_id VARCHAR(200), tool_calls JSON
);
CREATE TABLE conversations (
    id VARCHAR(200) NOT NULL PRIMARY KEY, created_at DATETIME NOT NULL, user_id VARCHAR(200)
);
CREATE TABLE memories (
    id VARCHAR(16) NOT NULL PRIMARY KEY, user_id VARCHAR(200) NOT NULL,
    text VARCHAR(200) NOT NULL, status VARCHAR(10) NOT NULL, created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL, closed_at DATETIME, replaces_id VARCHAR(16)
);
CREATE TABLE feedback (
    id VARCHAR(40) NOT NULL PRIMARY KEY, run_id VARCHAR(40) NOT NULL, user_id VARCHAR(200),
    user_key VARCHAR(200) NOT NULL, rating VARCHAR(8) NOT NULL, correction TEXT,
    status VARCHAR(24) NOT NULL, status_note TEXT, created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL, UNIQUE (run_id, user_key)
);
"""
T1 = "2026-11-02 09:15:00.123456"
T2 = "2026-11-02 09:16:30.000000"
T3 = "2026-11-03 18:00:00.000000"


def runs_db() -> bytes:
    """A container's runs.db: three runs (two in alice's conversation), memories of two
    users, and alice's feedback on a run."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "runs.db"
        db = sqlite3.connect(path)
        db.executescript(SCHEMA)
        calls = json.dumps([{"name": "web_search", "input": {"query": "x"}, "ok": True}])
        db.executemany(
            "INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (1, "run_a1", T1, "succeeded", json.dumps("I want my money back"),
                 "Sure, what's your order number?", "m", 10, 5, 120, None, "conv_alice",
                 "alice", "[]"),
                (2, "run_a2", T2, "succeeded", json.dumps("Order 123"), "Thanks!", "m", 11, 4,
                 90, None, "conv_alice", "alice", calls),
                (3, "run_b1", T3, "failed", json.dumps("hi"), None, "m", 0, 0, 5,
                 "Something went wrong running the agent.", None, "bob", None),
            ],
        )  # fmt: skip
        db.execute("INSERT INTO conversations VALUES ('conv_alice', ?, 'alice')", (T1,))
        db.executemany(
            "INSERT INTO memories VALUES (?,?,?,?,?,?,?,?)",
            [
                ("mem_a", "alice", "Prefers email", "active", T1, T1, None, None),
                ("mem_b", "bob", "Lives in Pune", "active", T3, T3, None, None),
                ("mem_c", "bob", "Lives in Delhi", "closed", T1, T3, T3, None),
            ],
        )
        db.execute(
            "INSERT INTO feedback VALUES ('fb_1','run_a1','alice','alice','down',"
            "'Ask for the order number first','received',NULL,?,?)",
            (T2, T2),
        )
        db.commit()
        db.close()
        return path.read_bytes()


async def legacy_agent(
    app, fake_target: FakeTarget, db: bytes | None, token_tools: list[str] | None = None
) -> dict:
    """A chat agent deployed as a container before agents moved inside Zerolag: its record
    names the container, which holds its key and token in its environment and its history
    in `runs.db` (`db`; None: no file)."""
    c, owner = await login(app)
    pid, build_id = await ready_project(app, owner)
    key = f"zla_{secrets.token_urlsafe(24)}"
    async with app.state.sessionmaker() as s:
        rt = AgentRuntime(project_id=pid, owner_id=owner, slug="refund-helper")
        s.add(rt)
        await s.flush()
        token, row = await issue_token(
            s, owner, "agent", "Deployed agent", agent_id=rt.id, tools=token_tools
        )
        rt.deployed_build_id = build_id
        rt.deployed_container = NAME
        rt.deployed_status = "running"
        rt.agent_key_hash = hash_token(key)
        rt.agent_key_sealed = seal(key, app.state.settings)
        rt.agent_token_id = row.id
        rt.deployed_at = datetime.now(UTC)
        await s.commit()
    labels = {"zerolag.owner": owner, "zerolag.project": pid}
    env = {"AGENT_API_KEY": key, "MODEL_API_KEY": token}
    await fake_target.run(
        NAME, f"zerolag-agent/refund-helper:{build_id}", env, labels, "deployed", {VOLUME: "/agent/data"}
    )  # fmt: skip
    if db is not None:
        fake_target.files[NAME] = {DB_PATH: db}
        fake_target.volume_files[VOLUME] = {DB_PATH: db}  # the file lives on the volume
    return {"c": c, "owner": owner, "pid": pid, "build_id": build_id, "key": key, "token": token}


def image_of(a: dict) -> str:
    return f"zerolag-agent/refund-helper:{a['build_id']}"


def changed(db: bytes, sql: str, *params) -> bytes:
    """`db` after one statement."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "runs.db"
        path.write_bytes(db)
        conn = sqlite3.connect(path)
        conn.execute(sql, params)
        conn.commit()
        conn.close()
        return path.read_bytes()


async def native_memory(app, pid: str, memory_id: str) -> NativeMemory:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(NativeMemory).where(NativeMemory.project_id == pid, NativeMemory.id == memory_id)
        )


async def counts(app, pid: str) -> dict[str, int]:
    out = {}
    async with app.state.sessionmaker() as s:
        for label, model in (
            ("runs", NativeRun),
            ("conversations", NativeConversation),
            ("memories", NativeMemory),
            ("feedback", NativeFeedback),
        ):
            out[label] = await s.scalar(
                select(func.count())
                .select_from(model)
                .where(model.project_id == pid, model.env == "deployed", model.session == "")
            )
    return out


@pytest.fixture(autouse=True)
async def _settled(app):
    yield
    await settle_all(app)


async def test_legacy_agent_moves_on_redeploy(app, upstream_mock, fake_target):
    Upstream(upstream_mock)
    a = await legacy_agent(app, fake_target, runs_db())
    c, pid = a["c"], a["pid"]
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 200, r.text
    assert "apiKey" not in r.json()  # the container's key is kept
    await deploy.settle(app, pid)
    shown = (await c.get(f"/api/projects/{pid}/deployment")).json()
    assert shown["status"] == "running" and shown["error"] is None, shown

    rt = await runtime(app, pid)
    assert rt.deployed_container == AgentScope(pid, "deployed").name()
    assert NAME not in fake_target.containers  # the old container is gone
    assert VOLUME in fake_target.volumes  # its volume stays
    [token] = await agent_tokens(app, a["owner"])  # the container's token, now sealed
    assert rt.agent_token_id == token.id
    assert await counts(app, pid) == {"runs": 3, "conversations": 1, "memories": 3, "feedback": 1}

    auth = bearer(a["key"])
    async with public_client(app) as pub:
        base = "/agents/refund-helper"
        listed = await pub.get(f"{base}/v1/runs?allUsers=true", headers=auth)
        assert listed.status_code == 200, listed.text
        runs = listed.json()["runs"]
        assert [x["id"] for x in runs] == ["run_b1", "run_a2", "run_a1"]  # order kept
        one = (await pub.get(f"{base}/v1/runs/run_a2?allUsers=true", headers=auth)).json()
        assert one["input"] == "Order 123" and one["output"] == "Thanks!"
        assert one["conversation_id"] == "conv_alice"
        assert one["tool_calls"][0]["name"] == "web_search"
        assert datetime.fromisoformat(one["created_at"]) == datetime(
            2026, 11, 2, 9, 16, 30, tzinfo=UTC
        )
        alice = {**auth, "X-User-Id": "alice"}
        own = (await pub.get(f"{base}/v1/runs", headers=alice)).json()["runs"]
        assert [x["id"] for x in own] == ["run_a2", "run_a1"]
        for user, facts in (("alice", ["Prefers email"]), ("bob", ["Lives in Pune"])):
            mem = await pub.get(f"{base}/v1/users/{user}/memory", headers=auth)
            assert mem.status_code == 200, mem.text
            assert [m["text"] for m in mem.json()["memories"]] == facts
        fb = (await pub.get(f"{base}/v1/feedback", headers=auth)).json()["items"]
        assert [(f["id"], f["runId"], f["rating"]) for f in fb] == [("fb_1", "run_a1", "down")]
        # The conversation carries on inside Zerolag, with its earlier turns.
        more = await pub.post(
            f"{base}/v1/conversations/conv_alice/messages",
            json={"message": "Any news?"},
            headers=alice,
        )
        assert more.status_code == 200, more.text
    async with app.state.sessionmaker() as s:
        copied = await s.scalar(
            select(NativeRun).where(NativeRun.project_id == pid, NativeRun.id == "run_a1")
        )
        assert copied.runtime_version == "container" and copied.build_id == a["build_id"]
    await c.aclose()


async def test_legacy_copy_idempotent(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    first = await legacy.copy_from_container(app, a["pid"], NAME)
    assert first == legacy.CopyReport(runs=3, conversations=1, memories=3, feedback=1)
    again = await legacy.copy_from_container(app, a["pid"], NAME)
    assert again == legacy.CopyReport(runs=0, conversations=0, memories=0, feedback=0)
    assert await counts(app, a["pid"]) == {
        "runs": 3,
        "conversations": 1,
        "memories": 3,
        "feedback": 1,
    }
    await a["c"].aclose()


async def test_legacy_missing_container_fails_safely(app, fake_target):
    """Review Focus 1: the container is gone, its volume left, and no image of the agent's is
    left to read the volume through. Its history is never silently dropped: the deploy is
    refused and the agent stays exactly as it was."""
    a = await legacy_agent(app, fake_target, runs_db())
    c, pid = a["c"], a["pid"]
    del fake_target.containers[NAME]
    before = await runtime(app, pid)
    with pytest.raises(legacy.LegacyUnreadable):
        await legacy.copy_from_container(app, pid, NAME)

    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 503 and r.json() == {"detail": MOVE_FAILED}
    after = await runtime(app, pid)
    for column in (
        "deployed_container",
        "deployed_status",
        "deployed_build_id",
        "agent_key_hash",
        "agent_key_sealed",
        "agent_token_id",
        "agent_token_sealed",
    ):
        assert getattr(after, column) == getattr(before, column), column
    assert VOLUME in fake_target.volumes
    assert len(await agent_tokens(app, a["owner"])) == 1
    assert await counts(app, pid) == {"runs": 0, "conversations": 0, "memories": 0, "feedback": 0}
    await c.aclose()


async def test_legacy_unreadable_history_keeps_the_container(app, fake_target):
    """The container is there but its history can't be read: the deploy fails with the
    sentence, the container keeps serving with its key, nothing is half-moved."""
    a = await legacy_agent(app, fake_target, None)  # no runs.db in it
    c, pid = a["c"], a["pid"]
    r = await c.post(f"/api/projects/{pid}/deploy", json={"rotateKey": True})
    assert r.status_code == 200, r.text
    await deploy.settle(app, pid)
    shown = (await c.get(f"/api/projects/{pid}/deployment")).json()
    assert shown["status"] == "running" and shown["error"] == MOVE_FAILED
    rt = await runtime(app, pid)
    assert rt.deployed_container == NAME
    assert rt.agent_key_hash == hash_token(a["key"])  # the container's key, not the new one
    assert NAME in fake_target.containers
    tokens = await agent_tokens(app, a["owner"])
    assert [t.revoked_at is None for t in tokens] == [True]
    await c.aclose()


async def test_read_file_from_fake_target(fake_target: FakeTarget):
    labels = {"zerolag.owner": "u", "zerolag.project": "p"}
    await fake_target.run("zl-deployed-x", "img", {}, labels, "deployed")
    fake_target.files["zl-deployed-x"] = {DB_PATH: b"data"}
    assert await fake_target.read_file("zl-deployed-x", DB_PATH) == b"data"
    assert await fake_target.read_file("zl-deployed-x", "/nope") is None
    await fake_target.stop("zl-deployed-x")
    assert await fake_target.read_file("zl-deployed-x", DB_PATH) == b"data"  # stopped is fine
    await fake_target.remove("zl-deployed-x")
    assert await fake_target.read_file("zl-deployed-x", DB_PATH) is None


async def test_local_docker_reads_one_file_from_a_managed_container(monkeypatch):
    import io
    import tarfile

    import docker.errors
    from test_runtime_target import StubClient, StubContainer, local

    from zerolag.runtime import target as target_module

    def archive(content: bytes) -> list[bytes]:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            info = tarfile.TarInfo("runs.db")
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
        raw = buf.getvalue()
        return [raw[i : i + 1000] for i in range(0, len(raw), 1000)]  # streamed in chunks

    client = StubClient()
    mine = StubContainer("zl-deployed-a", {"zerolag.managed": "true"}, status="exited")
    body = b"x" * 5000
    mine.get_archive = lambda path: (
        (archive(body), {})
        if path == DB_PATH
        else (_ for _ in ()).throw(docker.errors.NotFound("no such file"))
    )
    theirs = StubContainer("zl-deployed-b", {})
    theirs.get_archive = lambda path: (archive(b"not ours"), {})
    client.containers.items += [mine, theirs]
    docker_target = local(client)
    assert await docker_target.read_file("zl-deployed-a", DB_PATH) == body  # stopped is fine
    assert await docker_target.read_file("zl-deployed-a", "/agent/data/none") is None
    assert await docker_target.read_file("zl-deployed-b", DB_PATH) is None  # not labelled
    assert await docker_target.read_file("zl-deployed-c", DB_PATH) is None
    monkeypatch.setattr(target_module, "READ_FILE_MAX_BYTES", 1000)
    with pytest.raises(target_module.RunFailed):
        await docker_target.read_file("zl-deployed-a", DB_PATH)


async def test_runs_served_before_the_switch_are_copied_too(
    app, upstream_mock, fake_target, monkeypatch
):
    """The container may answer runs between the first copy and the switch: they are copied
    once it has stopped, before it is removed."""
    Upstream(upstream_mock)
    a = await legacy_agent(app, fake_target, runs_db())
    c, pid = a["c"], a["pid"]
    real = legacy.copy_from_container
    copies = 0

    async def copy_then_serve(app_, project_id, container, build_id=None, **kw):
        nonlocal copies
        copies += 1
        report = await real(app_, project_id, container, build_id, **kw)
        if copies == 1:  # a run the container answers after the first copy
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / "runs.db"
                path.write_bytes(fake_target.files[NAME][DB_PATH])
                db = sqlite3.connect(path)
                db.execute(
                    "INSERT INTO runs VALUES (4,'run_late',?,'succeeded','\"late\"','ok','m',"
                    "1,1,1,NULL,NULL,'carol','[]')",
                    (T3,),
                )
                db.commit()
                db.close()
                fake_target.files[NAME][DB_PATH] = path.read_bytes()
        return report

    monkeypatch.setattr(legacy, "copy_from_container", copy_then_serve)
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 200, r.text
    await deploy.settle(app, pid)
    assert copies == 2
    assert NAME not in fake_target.containers
    assert (await counts(app, pid))["runs"] == 4
    await c.aclose()


# --- fix round 1: the volume, rows changed in place, a move finished at startup -------------


async def test_container_gone_history_moves_from_the_volume(app, upstream_mock, fake_target):
    """The container is gone but its volume and an image of the agent's are there: the
    history is read from the volume (through a container that is never started)."""
    Upstream(upstream_mock)
    a = await legacy_agent(app, fake_target, runs_db())
    c, pid = a["c"], a["pid"]
    del fake_target.containers[NAME]
    fake_target.images[image_of(a)] = {}
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 200, r.text
    assert r.json()["apiKey"] != a["key"]  # its key went with the container
    await deploy.settle(app, pid)
    rt = await runtime(app, pid)
    assert (
        rt.deployed_status == "running"
        and rt.deployed_container == AgentScope(pid, "deployed").name()
    )
    assert rt.legacy_copied_at is not None
    assert await counts(app, pid) == {"runs": 3, "conversations": 1, "memories": 3, "feedback": 1}
    assert fake_target.containers == {} and VOLUME in fake_target.volumes
    await c.aclose()


async def test_undeployed_container_agent_moves_from_its_volume(app, upstream_mock, fake_target):
    """Undeployed as a container (its container removed), deployed again inside Zerolag:
    the history on its volume comes along."""
    Upstream(upstream_mock)
    a = await legacy_agent(app, fake_target, runs_db())
    c, pid = a["c"], a["pid"]
    assert (await c.post(f"/api/projects/{pid}/undeploy", json={})).status_code == 200
    assert NAME not in fake_target.containers
    fake_target.images[image_of(a)] = {}
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 200, r.text
    await deploy.settle(app, pid)
    assert (await runtime(app, pid)).legacy_copied_at is not None
    assert await counts(app, pid) == {"runs": 3, "conversations": 1, "memories": 3, "feedback": 1}
    async with public_client(app) as pub:
        listed = await pub.get(
            "/agents/refund-helper/v1/runs?allUsers=true", headers=bearer(r.json()["apiKey"])
        )
    assert [x["id"] for x in listed.json()["runs"]] == ["run_b1", "run_a2", "run_a1"]
    await c.aclose()


async def test_an_agent_without_a_volume_deploys_and_is_marked_moved(
    app, upstream_mock, fake_target
):
    """Undeployed before it ever kept history on a volume: nothing to move, nothing to refuse."""
    Upstream(upstream_mock)
    a = await legacy_agent(app, fake_target, None)
    c, pid = a["c"], a["pid"]
    assert (await c.post(f"/api/projects/{pid}/undeploy", json={})).status_code == 200
    del fake_target.volumes[VOLUME]
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 200, r.text
    await deploy.settle(app, pid)
    rt = await runtime(app, pid)
    assert rt.deployed_status == "running" and rt.legacy_copied_at is not None
    await c.aclose()


async def test_a_native_agent_is_marked_moved_on_its_first_deploy(app, upstream_mock, fake_target):
    from test_runtime_deploy import deploy_now

    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner)
    await deploy_now(app, c, pid)
    assert (await runtime(app, pid)).legacy_copied_at is not None
    await c.aclose()


async def test_rows_changed_in_the_container_update_their_copies(app, fake_target):
    """Before the switch the container is the source of truth: a fact it closed, feedback it
    answered, reach the copies on the next copy. Runs stay as first copied."""
    a = await legacy_agent(app, fake_target, runs_db())
    pid = a["pid"]
    await legacy.copy_from_container(app, pid, NAME)
    db = changed(
        fake_target.files[NAME][DB_PATH],
        "UPDATE memories SET status='closed', closed_at=?, updated_at=? WHERE id='mem_a'",
        T3,
        T3,
    )
    db = changed(db, "UPDATE feedback SET status='applied', status_note='done' WHERE id='fb_1'")
    db = changed(db, "UPDATE runs SET output='rewritten' WHERE id='run_a1'")
    fake_target.files[NAME][DB_PATH] = db
    again = await legacy.copy_from_container(app, pid, NAME)
    assert again == legacy.CopyReport(runs=0, conversations=0, memories=1, feedback=1)
    mem = await native_memory(app, pid, "mem_a")
    assert mem.status == "closed" and mem.closed_at == datetime(2026, 11, 3, 18, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        fb = await s.scalar(select(NativeFeedback).where(NativeFeedback.project_id == pid))
        run = await s.scalar(
            select(NativeRun).where(NativeRun.project_id == pid, NativeRun.id == "run_a1")
        )
    assert (fb.status, fb.status_note) == ("applied", "done")
    assert run.output == "Sure, what's your order number?"  # append-only
    await a["c"].aclose()


async def test_after_the_switch_a_copy_only_adds(app, fake_target):
    """After the switch the native rows are the truth: a later copy never overwrites them."""
    a = await legacy_agent(app, fake_target, runs_db())
    pid = a["pid"]
    await legacy.copy_from_container(app, pid, NAME)
    fake_target.files[NAME][DB_PATH] = changed(
        fake_target.files[NAME][DB_PATH], "UPDATE memories SET status='closed' WHERE id='mem_a'"
    )
    again = await legacy.copy_from_container(app, pid, NAME, update=False)
    assert again == legacy.NOTHING
    assert (await native_memory(app, pid, "mem_a")).status == "active"
    await a["c"].aclose()


async def test_a_malformed_history_file_gives_the_move_sentence(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    db = changed(fake_target.files[NAME][DB_PATH], "ALTER TABLE memories DROP COLUMN text")
    fake_target.files[NAME][DB_PATH] = db
    with pytest.raises(legacy.LegacyUnreadable) as e:
        await legacy.copy_from_container(app, a["pid"], NAME)
    assert str(e.value) == MOVE_FAILED
    await a["c"].aclose()


async def test_the_old_token_is_revoked_only_once_the_container_stopped(
    app, upstream_mock, fake_target, monkeypatch
):
    """The build's tools changed, so the agent gets a new token; the container's requests in
    flight keep the old one until it has stopped."""
    Upstream(upstream_mock)
    a = await legacy_agent(app, fake_target, runs_db(), token_tools=["calculator"])
    c, pid = a["c"], a["pid"]
    [old] = await agent_tokens(app, a["owner"])
    seen: list[object] = []
    real_stop = fake_target.stop

    async def stop(name):
        async with app.state.sessionmaker() as s:
            seen.append((await s.get(type(old), old.id)).revoked_at)
        await real_stop(name)

    monkeypatch.setattr(fake_target, "stop", stop)
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 200, r.text
    await deploy.settle(app, pid)
    assert seen == [None]  # still valid while the container was stopping
    tokens = {t.id: t for t in await agent_tokens(app, a["owner"])}
    assert tokens[old.id].revoked_at is not None
    assert (await runtime(app, pid)).agent_token_id != old.id
    await c.aclose()


async def _switch_with_a_failed_last_copy(app, upstream_mock, fake_target, monkeypatch) -> dict:
    """A move whose copy after the switch fails: the agent serves inside Zerolag, its old
    container is left stopped and `legacy_copied_at` stays empty. Runs it answered in the
    window (`run_late`) are only in its file."""
    Upstream(upstream_mock)
    a = await legacy_agent(app, fake_target, runs_db())
    real = legacy.copy_from_container

    async def first_only(app_, project_id, container, build_id=None, **kw):
        if kw.get("update") is False:
            raise legacy.LegacyUnreadable
        report = await real(app_, project_id, container, build_id, **kw)
        fake_target.files[NAME][DB_PATH] = changed(
            fake_target.files[NAME][DB_PATH],
            "INSERT INTO runs VALUES (4,'run_late',?,'succeeded','\"late\"','ok','m',"
            "1,1,1,NULL,NULL,'carol','[]')",
            T3,
        )
        return report

    monkeypatch.setattr(legacy, "copy_from_container", first_only)
    r = await a["c"].post(f"/api/projects/{a['pid']}/deploy", json={})
    assert r.status_code == 200, r.text
    await deploy.settle(app, a["pid"])
    monkeypatch.setattr(legacy, "copy_from_container", real)
    rt = await runtime(app, a["pid"])
    assert rt.deployed_container == AgentScope(a["pid"], "deployed").name()
    assert rt.legacy_copied_at is None
    assert NAME in fake_target.containers and fake_target.containers[NAME].status == "exited"
    assert (await counts(app, a["pid"]))["runs"] == 3
    return a


async def test_startup_finishes_a_move_whose_last_copy_failed(
    app, upstream_mock, fake_target, monkeypatch
):
    a = await _switch_with_a_failed_last_copy(app, upstream_mock, fake_target, monkeypatch)
    await deploy.startup(app)
    rt = await runtime(app, a["pid"])
    assert rt.legacy_copied_at is not None
    assert (await counts(app, a["pid"]))["runs"] == 4  # the window's run arrived
    async with app.state.sessionmaker() as s:
        late = await s.scalar(
            select(NativeRun).where(NativeRun.project_id == a["pid"], NativeRun.id == "run_late")
        )
    assert late.runtime_version == "container" and late.build_id is None  # its build unknown
    assert NAME not in fake_target.containers  # swept once copied; the volume stays
    assert VOLUME in fake_target.volumes
    await a["c"].aclose()


async def test_startup_keeps_the_container_while_the_move_cant_finish(
    app, upstream_mock, fake_target, monkeypatch
):
    a = await _switch_with_a_failed_last_copy(app, upstream_mock, fake_target, monkeypatch)
    fake_target.files[NAME][DB_PATH] = b"not sqlite"
    await deploy.startup(app)
    assert (await runtime(app, a["pid"])).legacy_copied_at is None
    assert NAME in fake_target.containers  # never swept while its history is owed
    await a["c"].aclose()


async def test_startup_finishes_a_move_from_the_volume_once_the_container_is_gone(
    app, upstream_mock, fake_target, monkeypatch
):
    a = await _switch_with_a_failed_last_copy(app, upstream_mock, fake_target, monkeypatch)
    fake_target.volume_files[VOLUME] = {DB_PATH: fake_target.files[NAME][DB_PATH]}
    del fake_target.containers[NAME]
    fake_target.images[image_of(a)] = {}
    await deploy.startup(app)
    assert (await runtime(app, a["pid"])).legacy_copied_at is not None
    assert (await counts(app, a["pid"]))["runs"] == 4
    await a["c"].aclose()


OURS = {"owner_id": "u", "project_id": "p"}  # the labels the volume tests' volumes carry


async def test_fake_target_reads_only_deployed_volumes(fake_target: FakeTarget):
    from zerolag.runtime.target import ImageMissing, VolumeFileMissing, VolumeNotTheAgents

    labels = {"zerolag.owner": "u", "zerolag.project": "p"}
    await fake_target.run(
        "zl-deployed-x", "img", {}, labels, "deployed", {"zl-data-x": "/agent/data"}
    )
    fake_target.images["zerolag-agent/x:b"] = {}
    fake_target.volume_files["zl-data-x"] = {DB_PATH: b"data"}
    read = fake_target.read_volume_file
    assert await read("zl-data-x", DB_PATH, "zerolag-agent/x:b", **OURS) == b"data"
    assert await read("zl-data-y", DB_PATH, "zerolag-agent/x:b", **OURS) is None
    with pytest.raises(ImageMissing):
        await read("zl-data-x", DB_PATH, "zerolag-agent/x:gone", **OURS)
    with pytest.raises(VolumeFileMissing):
        await read("zl-data-x", "/agent/data/none", "zerolag-agent/x:b", **OURS)
    with pytest.raises(ValueError):
        await read("zl-pdata-x", DB_PATH, "zerolag-agent/x:b", **OURS)
    with pytest.raises(VolumeNotTheAgents):  # another project
        await read("zl-data-x", DB_PATH, "zerolag-agent/x:b", owner_id="u", project_id="q")
    # The agent is its project: a handed-over agent's volume keeps its giver's owner label.
    handed = await read("zl-data-x", DB_PATH, "zerolag-agent/x:b", owner_id="v", project_id="p")
    assert handed == b"data"


async def test_local_docker_reads_a_volume_through_a_container_it_never_starts():
    import io
    import tarfile

    import docker.errors
    from test_runtime_target import StubClient, StubContainer, StubVolume, local

    from zerolag.runtime.target import ImageMissing, VolumeFileMissing, VolumeNotTheAgents

    def archive(content: bytes) -> list[bytes]:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            info = tarfile.TarInfo("runs.db")
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
        return [buf.getvalue()]

    client = StubClient()
    ours = {"zerolag.managed": "true", "zerolag.owner": "u", "zerolag.project": "p"}
    client.volumes.items["zl-data-a"] = StubVolume(
        "zl-data-a", {**ours, "zerolag.role": "deployed"}
    )
    client.volumes.items["zl-data-b"] = StubVolume("zl-data-b", {"other": "x"})  # not ours
    made: list[tuple[str, dict]] = []
    started: list[str] = []

    def create(image, **kw):
        if image == "zerolag-agent/a:gone":
            raise docker.errors.ImageNotFound("no image")
        made.append((image, kw))
        c = StubContainer(kw["name"], kw["labels"], status="created")
        files = {DB_PATH: b"history"} if kw["volumes"].get("zl-data-a") else {}
        c.get_archive = lambda path: (
            (archive(files[path]), {})
            if path in files
            else (_ for _ in ()).throw(docker.errors.NotFound("no file"))
        )
        c.start = lambda: started.append(kw["name"])
        c.remove = lambda **_: (
            client.containers.items.remove(c) if c in client.containers.items else None
        )
        client.containers.items.append(c)
        return c

    client.containers.create = create
    target = local(client)
    read = target.read_volume_file
    assert await read("zl-data-a", DB_PATH, "zerolag-agent/a:b", **OURS) == b"history"
    [(image, kw)] = made
    assert image == "zerolag-agent/a:b"
    assert kw["volumes"] == {"zl-data-a": {"bind": "/agent/data", "mode": "ro"}}
    assert kw["network_disabled"] is True
    assert kw["labels"] == {**ours, "zerolag.role": "deployed"}
    assert kw["name"].startswith("zl-move_zl-data-a_")
    assert started == [] and client.containers.items == []  # never started, removed
    assert await read("zl-data-b", DB_PATH, "zerolag-agent/a:b", **OURS) is None
    assert await read("zl-data-c", DB_PATH, "zerolag-agent/a:b", **OURS) is None
    with pytest.raises(VolumeNotTheAgents):  # another project
        await read("zl-data-a", DB_PATH, "zerolag-agent/a:b", owner_id="u", project_id="q")
    assert len(made) == 1  # that made no container
    # A handed-over agent's volume keeps its giver's owner label: still the agent's.
    assert (
        await read("zl-data-a", DB_PATH, "zerolag-agent/a:b", owner_id="v", project_id="p")
        == b"history"
    )
    assert len(made) == 2 and client.containers.items == []
    with pytest.raises(ImageMissing):
        await read("zl-data-a", DB_PATH, "zerolag-agent/a:gone", **OURS)
    with pytest.raises(VolumeFileMissing):
        await read("zl-data-a", "/agent/data/none", "zerolag-agent/a:b", **OURS)
    assert client.containers.items == []
    with pytest.raises(ValueError):
        await read("zl-pdata-a", DB_PATH, "zerolag-agent/a:b", **OURS)


async def test_volume_moves_through_the_apis_own_image_when_the_agents_are_gone(
    app, upstream_mock, fake_target
):
    """Image cleanup pruned every image of the agent's: the volume is read through the API's
    own (local) image instead, and the history still moves."""
    Upstream(upstream_mock)
    a = await legacy_agent(app, fake_target, runs_db())
    c, pid = a["c"], a["pid"]
    assert (await c.post(f"/api/projects/{pid}/undeploy", json={})).status_code == 200
    assert not any(t.startswith("zerolag-agent/") for t in fake_target.images)
    fake_target.api_image = "sha256:zerolag-api"
    fake_target.images["sha256:zerolag-api"] = {}
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 200, r.text
    await deploy.settle(app, pid)
    assert (await runtime(app, pid)).legacy_copied_at is not None
    assert await counts(app, pid) == {"runs": 3, "conversations": 1, "memories": 3, "feedback": 1}
    await c.aclose()


async def test_the_configured_api_image_reads_the_volume(app, upstream_mock, fake_target):
    Upstream(upstream_mock)
    a = await legacy_agent(app, fake_target, runs_db())
    c, pid = a["c"], a["pid"]
    assert (await c.post(f"/api/projects/{pid}/undeploy", json={})).status_code == 200
    app.state.settings = app.state.settings.model_copy(update={"api_image": "zerolag-api:local"})
    fake_target.images["zerolag-api:local"] = {}
    report = await legacy.copy_from_volume(app, pid, "refund-helper", a["build_id"])
    assert report is not None and report.runs == 3
    await c.aclose()


async def test_another_agents_volume_is_never_read(app, upstream_mock, fake_target):
    """A volume under the agent's name whose labels name another project: the deploy is
    refused with the move sentence and nothing is copied."""
    Upstream(upstream_mock)
    a = await legacy_agent(app, fake_target, runs_db())
    c, pid = a["c"], a["pid"]
    assert (await c.post(f"/api/projects/{pid}/undeploy", json={})).status_code == 200
    fake_target.images[image_of(a)] = {}
    fake_target.volumes[VOLUME] = {**fake_target.volumes[VOLUME], "zerolag.project": "prj_other"}
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 503 and r.json() == {"detail": MOVE_FAILED}, r.text
    assert await counts(app, pid) == {"runs": 0, "conversations": 0, "memories": 0, "feedback": 0}
    with pytest.raises(legacy.LegacyUnreadable):
        await legacy.copy_from_volume(app, pid, "refund-helper", a["build_id"])
    await c.aclose()


async def test_local_docker_own_image_is_the_api_containers(monkeypatch):
    """Read from the API's own container (its hostname is its id), never changed; outside a
    container there is none."""
    import socket
    from types import SimpleNamespace

    import docker.errors
    from test_runtime_target import StubClient, local

    client = StubClient()
    me = SimpleNamespace(id="abc123" + "0" * 58, image=SimpleNamespace(id="sha256:api"))
    asked: list[str] = []

    def get(name):
        asked.append(name)
        if name == "abc123":
            return me
        raise docker.errors.NotFound("no such container")

    client.containers.get = get
    monkeypatch.setattr(socket, "gethostname", lambda: "abc123")
    assert await local(client).own_image() == "sha256:api"
    monkeypatch.setattr(socket, "gethostname", lambda: "laptop.local")
    assert await local(client).own_image() is None
    assert asked == ["abc123", "laptop.local"]


async def test_local_docker_own_image_ignores_a_container_named_like_the_hostname(monkeypatch):
    """`containers.get` also matches by name: a container (maybe another project's) named
    like the API's hostname is not the API's own unless its id starts with the hostname."""
    import socket
    from types import SimpleNamespace

    from test_runtime_target import StubClient, local

    client = StubClient()
    other = SimpleNamespace(id="f00d" * 16, image=SimpleNamespace(id="sha256:theirs"))
    client.containers.get = lambda name: other
    monkeypatch.setattr(socket, "gethostname", lambda: "api-host")
    assert await local(client).own_image() is None
    monkeypatch.setattr(socket, "gethostname", lambda: "")
    assert await local(client).own_image() is None
    monkeypatch.setattr(socket, "gethostname", lambda: "f00df00d")
    assert await local(client).own_image() == "sha256:theirs"  # a real id prefix


@pytest.mark.usefixtures("kdb")
async def test_a_handed_over_agents_history_moves_on_redeploy(app, upstream_mock, fake_target):
    """A container agent handed over to a colleague (`orgs.handover`): its volume keeps the
    giver's owner label (Docker can't relabel one), and the receiver's redeploy still moves
    its history from it."""
    from zerolag.accounts.models import User
    from zerolag.orgs import service as orgs
    from zerolag.orgs import shares

    Upstream(upstream_mock)
    a = await legacy_agent(app, fake_target, runs_db())
    c, giver, pid = a["c"], a["owner"], a["pid"]
    assert (await c.post(f"/api/projects/{pid}/undeploy", json={})).status_code == 200
    assert NAME not in fake_target.containers and VOLUME in fake_target.volumes
    fake_target.images[image_of(a)] = {}
    receiver_c, receiver = await login(app)
    async with app.state.sessionmaker() as db:
        admin, user = await db.get(User, giver), await db.get(User, receiver)
        invite = await orgs.invite(db, admin, user.email, "member")
        await orgs.accept(db, user, invite.id)
        org_id = (await orgs.membership(db, giver)).org_id
        await shares.share(db, admin, "agent", pid, "organisation", org_id)
        await db.commit()
    r = await c.post(
        f"/api/organisation/members/{giver}/handover",
        json={"to_user_id": receiver, "project_ids": [pid], "skill_ids": []},
    )
    assert r.status_code == 200, r.text
    assert fake_target.volumes[VOLUME]["zerolag.owner"] == giver  # the giver's label stays

    r = await receiver_c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 200, r.text
    await deploy.settle(app, pid)
    rt = await runtime(app, pid)
    assert rt.owner_id == receiver and rt.deployed_status == "running"
    assert rt.legacy_copied_at is not None
    assert await counts(app, pid) == {"runs": 3, "conversations": 1, "memories": 3, "feedback": 1}
    await c.aclose()
    await receiver_c.aclose()
