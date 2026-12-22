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


async def legacy_agent(app, fake_target: FakeTarget, db: bytes | None) -> dict:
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
        token, row = await issue_token(s, owner, "agent", "Deployed agent", agent_id=rt.id)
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
    return {"c": c, "owner": owner, "pid": pid, "build_id": build_id, "key": key, "token": token}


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
    """Review Focus 1: the container is gone, its volume left. Its history is never silently
    dropped: the deploy is refused and the agent stays exactly as it was."""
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

    async def copy_then_serve(app_, project_id, container, build_id=None):
        nonlocal copies
        copies += 1
        report = await real(app_, project_id, container, build_id)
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
