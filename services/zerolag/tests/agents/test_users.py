"""Callers' users (`X-User-Id`), ported from templates/{chat,io}/tests/test_users.py. The
SQLite column-upgrade test is gone (Alembic owns the schema); MCP and A2A are in test_mcp_a2a.py."""

import pytest

BAD = "X-User-Id must be 1–200 printable characters."

both = pytest.mark.parametrize("template_name", ["chat", "io"])


def user(agent, name):
    return {**agent.auth, "X-User-Id": name}


async def say(agent, cid, message, headers):
    return await agent.client.post(
        f"/v1/conversations/{cid}/messages", json={"message": message}, headers=headers
    )


@both
@pytest.mark.parametrize("value", ["", "x" * 201, "a\x01b"])
async def test_invalid_user_header_is_400(make_native_agent, value):
    async with make_native_agent() as agent:
        r = await agent.client.get("/v1/runs", headers={**agent.auth, "X-User-Id": value})
        health = await agent.client.get("/health", headers={"X-User-Id": value})
        unauth = await agent.client.get("/v1/runs", headers={"X-User-Id": value})
    assert r.status_code == 400
    assert r.json() == {"detail": BAD}
    assert health.status_code == 200
    assert unauth.status_code == 401


@both
async def test_runs_are_listed_and_read_per_user(make_native_agent):
    async with make_native_agent(replies=["x"]) as agent:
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


@both
async def test_key_holder_reads_every_users_runs_with_all_users_flag(make_native_agent):
    async with make_native_agent(replies=["x", "y"]) as agent:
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


@both
async def test_delete_user_with_a_bad_id_is_400(make_native_agent):
    async with make_native_agent() as agent:
        r = await agent.client.delete("/v1/users/a%01b", headers=agent.auth)
    assert r.status_code == 400
    assert r.json() == {"detail": BAD}


async def test_io_delete_user_removes_only_theirs(make_native_agent):
    async with make_native_agent("io", replies=["1", "2"]) as agent:
        a, b = user(agent, "a"), user(agent, "b")
        await agent.client.post("/v1/runs", json={"input": "hi"}, headers=a)
        await agent.client.post("/v1/runs", json={"input": "hi"}, headers=b)
        gone = await agent.client.delete("/v1/users/a", headers=agent.auth)
        a_runs = (await agent.client.get("/v1/runs", headers=a)).json()["runs"]
        b_runs = (await agent.client.get("/v1/runs", headers=b)).json()["runs"]
    assert gone.status_code == 204
    assert gone.headers["X-Deleted"] == "1"
    assert a_runs == []
    assert len(b_runs) == 1


async def test_conversation_belongs_to_its_user(make_native_agent):
    async with make_native_agent("chat", replies=["one", "two", "three"]) as agent:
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


async def test_chat_delete_user_removes_only_theirs(make_native_agent):
    async with make_native_agent("chat", replies=["1", "2", "3"]) as agent:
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
