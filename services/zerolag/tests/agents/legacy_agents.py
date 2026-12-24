"""Agents deployed as containers before they moved inside Zerolag (chat and io): a record
naming the container, which holds the agent's key and token in its environment and its
history in `runs.db`. Shared by the move-on-redeploy tests and the bulk move's."""

import json
import secrets
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from test_runtime_deploy import login, ready_project

from zerolag.agents.models import NativeConversation, NativeFeedback, NativeMemory, NativeRun
from zerolag.assistant.runtime import seal
from zerolag.proxy.tokens import hash_token, issue_token
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import FakeTarget

NAME = "zl-deployed-refund-helper"
VOLUME = "zl-data-refund-helper"
DB_PATH = "/agent/data/runs.db"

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
    app,
    fake_target: FakeTarget,
    db: bytes | None,
    token_tools: list[str] | None = None,
    slug: str = "refund-helper",
) -> dict:
    """A chat agent deployed as a container before agents moved inside Zerolag: its record
    names the container (`zl-deployed-<slug>`), which holds its key and token in its
    environment and its history in `runs.db` (`db`; None: no file)."""
    name, volume = f"zl-deployed-{slug}", f"zl-data-{slug}"
    c, owner = await login(app)
    pid, build_id = await ready_project(app, owner)
    key = f"zla_{secrets.token_urlsafe(24)}"
    async with app.state.sessionmaker() as s:
        rt = AgentRuntime(project_id=pid, owner_id=owner, slug=slug)
        s.add(rt)
        await s.flush()
        token, row = await issue_token(
            s, owner, "agent", "Deployed agent", agent_id=rt.id, tools=token_tools
        )
        rt.deployed_build_id = build_id
        rt.deployed_container = name
        rt.deployed_status = "running"
        rt.agent_key_hash = hash_token(key)
        rt.agent_key_sealed = seal(key, app.state.settings)
        rt.agent_token_id = row.id
        rt.deployed_at = datetime.now(UTC)
        await s.commit()
    labels = {"zerolag.owner": owner, "zerolag.project": pid}
    env = {"AGENT_API_KEY": key, "MODEL_API_KEY": token}
    await fake_target.run(
        name, f"zerolag-agent/{slug}:{build_id}", env, labels, "deployed", {volume: "/agent/data"}
    )  # fmt: skip
    if db is not None:
        fake_target.files[name] = {DB_PATH: db}
        fake_target.volume_files[volume] = {DB_PATH: db}  # the file lives on the volume
    return {
        "c": c, "owner": owner, "pid": pid, "build_id": build_id, "key": key, "token": token,
        "slug": slug, "name": name, "volume": volume,
    }  # fmt: skip


def image_of(a: dict) -> str:
    return f"zerolag-agent/{a['slug']}:{a['build_id']}"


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
