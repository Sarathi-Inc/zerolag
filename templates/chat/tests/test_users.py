import dataclasses

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


def message_send(text, context_id):
    message = {
        "role": "user",
        "messageId": "m-1",
        "contextId": context_id,
        "parts": [{"kind": "text", "text": text}],
    }
    return {"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message": message}}


BAD = "X-User-Id must be 1–200 printable characters."


def user(agent, name):
    return {**agent.auth, "X-User-Id": name}


async def say(agent, cid, message, headers):
    return await agent.client.post(
        f"/v1/conversations/{cid}/messages", json={"message": message}, headers=headers
    )


@pytest.mark.parametrize("value", ["", "x" * 201, "a\x01b"])
async def test_invalid_user_header_is_400(make_agent, value):
    async with make_agent() as agent:
        r = await agent.client.get("/v1/runs", headers={**agent.auth, "X-User-Id": value})
        health = await agent.client.get("/health", headers={"X-User-Id": value})
        unauth = await agent.client.get("/v1/runs", headers={"X-User-Id": value})
    assert r.status_code == 400
    assert r.json() == {"detail": BAD}
    assert health.status_code == 200
    assert unauth.status_code == 401


async def test_conversation_belongs_to_its_user(make_agent):
    async with make_agent(replies=["one", "two", "three"]) as agent:
        a = user(agent, "a")
        cid = (await agent.client.post("/v1/conversations", headers=a)).json()["conversation_id"]
        assert (await say(agent, cid, "hi", a)).status_code == 200
        as_b = await say(agent, cid, "hi", user(agent, "b"))
        anon = await say(agent, cid, "hi", agent.auth)
        anon_cid = (await agent.client.post("/v1/conversations", headers=agent.auth)).json()[
            "conversation_id"
        ]
        anon_as_a = await say(agent, anon_cid, "hi", a)
    for r in (as_b, anon, anon_as_a):
        assert r.status_code == 404
        assert r.json()["detail"] == "No conversation with that id."


async def test_runs_are_listed_and_read_per_user(make_agent):
    async with make_agent(replies=["x"]) as agent:
        a, b = user(agent, "a"), user(agent, "b")
        run_id = (await agent.client.post("/v1/runs", json={"input": "hi"}, headers=a)).json()[
            "run_id"
        ]
        mine = (await agent.client.get("/v1/runs", headers=a)).json()["runs"]
        theirs = (await agent.client.get("/v1/runs", headers=b)).json()["runs"]
        anon = (await agent.client.get("/v1/runs", headers=agent.auth)).json()["runs"]
        as_b = await agent.client.get(f"/v1/runs/{run_id}", headers=b)
        as_a = await agent.client.get(f"/v1/runs/{run_id}", headers=a)
    assert [r["id"] for r in mine] == [run_id]
    assert theirs == [] and anon == []
    assert as_b.status_code == 404
    assert as_a.status_code == 200


async def test_delete_user_removes_only_theirs(make_agent):
    async with make_agent(replies=["1", "2", "3"]) as agent:
        a, b = user(agent, "a"), user(agent, "b")
        ca = (await agent.client.post("/v1/conversations", headers=a)).json()["conversation_id"]
        cb = (await agent.client.post("/v1/conversations", headers=b)).json()["conversation_id"]
        await say(agent, ca, "hi", a)
        await say(agent, cb, "hi", b)
        gone = await agent.client.delete("/v1/users/a", headers=agent.auth)
        a_after = await say(agent, ca, "hi", a)
        b_after = await say(agent, cb, "again", b)
        b_runs = (await agent.client.get("/v1/runs", headers=b)).json()["runs"]
    assert gone.status_code == 204
    assert gone.headers["X-Deleted"] == "2"  # one run and one conversation
    assert a_after.status_code == 404
    assert b_after.status_code == 200
    assert len(b_runs) == 2


async def test_mcp_and_a2a_honour_user_header(make_agent):
    async with make_agent(replies=["x", "y"]) as agent:
        a = user(agent, "a")
        cid = (await agent.client.post("/v1/conversations", headers=a)).json()["conversation_id"]
        as_b = dataclasses.replace(agent, auth=user(agent, "b"))
        async with as_b.mcp() as c:
            denied = await c.call_tool("send_message", {"message": "hi", "conversation_id": cid})
        assert denied.is_error
        r = await agent.client.post("/a2a", json=message_send("hi", "ctx-a"), headers=a)
        assert r.json()["result"]["parts"][0]["text"] == "x"
        run = await agent.app.state.runner.get(
            (await agent.client.get("/v1/runs", headers=a)).json()["runs"][0]["id"], "a"
        )
        other = await agent.client.post(
            "/a2a", json=message_send("hi", "ctx-a"), headers=user(agent, "b")
        )
    assert run.user_id == "a"
    assert "error" in other.json()


async def test_old_database_gains_user_columns(make_agent, tmp_path):
    async with make_agent(replies=["fresh"]) as seed:
        db = str(seed.app.state.settings.database_url)
    # an old database: tables without user_id, one row each
    old = db.replace("runs.db", "old.db")
    engine = create_async_engine(old)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE runs (seq INTEGER PRIMARY KEY AUTOINCREMENT, id VARCHAR(40), "
                "created_at DATETIME, status VARCHAR(16), input JSON, output TEXT, "
                "model VARCHAR(200), input_tokens INTEGER, output_tokens INTEGER, "
                "latency_ms INTEGER, error TEXT, conversation_id VARCHAR(200), tool_calls JSON)"
            )
        )
        await conn.execute(
            text("CREATE TABLE conversations (id VARCHAR(200) PRIMARY KEY, created_at DATETIME)")
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, created_at, status, input, model, input_tokens, "
                "output_tokens, latency_ms) VALUES ('run_old', '2026-01-01 00:00:00', "
                "'succeeded', '\"hi\"', 'm', 1, 1, 1)"
            )
        )
    await engine.dispose()
    async with make_agent(replies=["new"], settings={"database_url": old}) as agent:
        a = user(agent, "a")
        anon = (await agent.client.get("/v1/runs", headers=agent.auth)).json()["runs"]
        made = await agent.client.post("/v1/runs", json={"input": "hi"}, headers=a)
    assert [r["id"] for r in anon] == ["run_old"]
    assert made.status_code == 200


async def test_key_holder_reads_every_users_runs_with_all_users_flag(make_agent):
    async with make_agent(replies=["x", "y"]) as agent:
        a, b = user(agent, "a"), user(agent, "b")
        id_a = (await agent.client.post("/v1/runs", json={"input": "hi"}, headers=a)).json()[
            "run_id"
        ]
        id_b = (await agent.client.post("/v1/runs", json={"input": "hi"}, headers=b)).json()[
            "run_id"
        ]
        plain = (await agent.client.get("/v1/runs", headers=agent.auth)).json()["runs"]
        every = (await agent.client.get("/v1/runs?allUsers=true", headers=agent.auth)).json()[
            "runs"
        ]
        one = await agent.client.get(f"/v1/runs/{id_b}?allUsers=true", headers=agent.auth)
        plain_one = await agent.client.get(f"/v1/runs/{id_b}", headers=agent.auth)
        scoped = (await agent.client.get("/v1/runs?allUsers=true", headers=a)).json()["runs"]
        scoped_one = await agent.client.get(f"/v1/runs/{id_b}?allUsers=true", headers=a)
    assert plain == []
    assert {r["id"] for r in every} == {id_a, id_b}
    assert one.status_code == 200 and one.json()["id"] == id_b
    assert plain_one.status_code == 404
    assert [r["id"] for r in scoped] == [id_a]
    assert scoped_one.status_code == 404
