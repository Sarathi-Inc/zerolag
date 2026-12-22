"""Ratings on runs: scoping, replacement, the key holder's list and statuses, user erasure,
and the memory add. Ported from templates/{chat,io}/tests/test_feedback.py; the SQLite
table-upgrade test is gone (Alembic owns the schema)."""

import asyncio

import pytest

KEY_ONLY = "Send no X-User-Id to read every user's feedback."
MEMORY = {"remember": ["the user's preferred units"], "retentionDays": 30}

both = pytest.mark.parametrize("template_name", ["chat", "io"])


def user(agent, name):
    return {**agent.auth, "X-User-Id": name}


async def ask(agent, message, headers, cid=None):
    if cid is None:
        r = await agent.client.post("/v1/runs", json={"input": message}, headers=headers)
    else:
        r = await agent.client.post(
            f"/v1/conversations/{cid}/messages", json={"message": message}, headers=headers
        )
    assert r.status_code == 200, r.text
    return r.json()["run_id"]


async def rate(agent, run_id, headers, rating="down", **extra):
    return await agent.client.post(
        f"/v1/runs/{run_id}/feedback", json={"rating": rating, **extra}, headers=headers
    )


@both
async def test_rate_own_run_and_read_it_back(make_native_agent):
    async with make_native_agent(replies=["x"]) as agent:
        a = user(agent, "a")
        run_id = await ask(agent, "hi", a)
        r = await rate(agent, run_id, a, correction="Be shorter.")
        got = await agent.client.get(f"/v1/runs/{run_id}/feedback", headers=a)
        none = await agent.client.get(f"/v1/runs/{run_id}/feedback", headers=user(agent, "b"))
    assert r.status_code == 200
    body = r.json()
    assert body["id"].startswith("fbk_") and len(body["id"]) == 16
    assert body["rating"] == "down" and body["correction"] == "Be shorter."
    assert body["status"] == "received" and body["statusNote"] is None
    assert set(body) == {
        "id", "rating", "correction", "status", "statusNote", "createdAt", "updatedAt"
    }  # fmt: skip
    assert got.json() == body
    assert none.status_code == 404 and none.json()["detail"] == "No feedback on that run."


@both
async def test_rating_again_replaces_it_and_resets_the_status(make_native_agent):
    async with make_native_agent(replies=["x"]) as agent:
        a = user(agent, "a")
        run_id = await ask(agent, "hi", a)
        first = (await rate(agent, run_id, a, correction="No")).json()
        await agent.client.put(
            f"/v1/feedback/{first['id']}/status",
            json={"status": "case_added", "note": "ok"},
            headers=agent.auth,
        )
        second = (await rate(agent, run_id, a, rating="up")).json()
        listed = (await agent.client.get("/v1/feedback", headers=agent.auth)).json()["items"]
    assert second["id"] == first["id"] and second["rating"] == "up"
    assert second["correction"] is None and second["status"] == "received"
    assert second["statusNote"] is None and second["createdAt"] == first["createdAt"]
    assert len(listed) == 1


@both
async def test_anonymous_caller_rates_a_no_user_run_once(make_native_agent):
    async with make_native_agent(replies=["x"]) as agent:
        run_id = await ask(agent, "hi", agent.auth)
        a = await rate(agent, run_id, agent.auth, rating="up")
        b = await rate(agent, run_id, agent.auth, rating="down")
        items = (await agent.client.get("/v1/feedback", headers=agent.auth)).json()["items"]
    assert a.json()["id"] == b.json()["id"]
    assert [(i["userId"], i["rating"]) for i in items] == [(None, "down")]


@both
async def test_only_the_runs_own_user_may_rate(make_native_agent):
    async with make_native_agent(replies=["x", "y"]) as agent:
        a = user(agent, "a")
        mine = await ask(agent, "hi", a)
        anon = await ask(agent, "hi", agent.auth)
        as_b = await rate(agent, mine, user(agent, "b"))
        anon_as_a = await rate(agent, anon, a)
        missing = await rate(agent, "run_nope", a)
    for r in (as_b, anon_as_a, missing):
        assert r.status_code == 404 and r.json()["detail"] == "No run with that id."


@both
async def test_bad_bodies_are_422(make_native_agent):
    async with make_native_agent(replies=["x"]) as agent:
        a = user(agent, "a")
        run_id = await ask(agent, "hi", a)
        long = await rate(agent, run_id, a, correction="x" * 2001)
        edge = await rate(agent, run_id, a, correction="x" * 2000)
        sideways = await rate(agent, run_id, a, rating="meh")
        extra = await rate(agent, run_id, a, other=1)
    assert [r.status_code for r in (long, edge, sideways, extra)] == [422, 200, 422, 422]


async def test_key_holder_lists_items_with_run_and_history(make_native_agent):
    async with make_native_agent(replies=["r1", "r2", "r3"]) as agent:
        a = user(agent, "a")
        cid = (await agent.client.post("/v1/conversations", headers=a)).json()["conversation_id"]
        await ask(agent, "one", a, cid)
        await ask(agent, "two", a, cid)
        third = await ask(agent, "three", a, cid)
        await rate(agent, third, a, correction="Wrong.")
        r = await agent.client.get("/v1/feedback", headers=agent.auth)
    item = r.json()["items"][0]
    assert r.json()["next"] is None
    assert item["runId"] == third and item["userId"] == "a" and item["rating"] == "down"
    assert item["correction"] == "Wrong." and item["status"] == "received"
    assert set(item) == {
        "id", "runId", "userId", "rating", "correction", "status", "createdAt", "updatedAt",
        "run", "history",
    }  # fmt: skip
    assert item["run"]["input"] == "three" and item["run"]["output"] == "r3"
    assert item["run"]["conversationId"] == cid and item["run"]["createdAt"]
    assert item["history"] == [
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "r1"},
        {"role": "user", "content": "two"},
        {"role": "assistant", "content": "r2"},
    ]


async def test_history_stops_at_the_rated_run(make_native_agent):
    async with make_native_agent(replies=["r1", "r2"]) as agent:
        a = user(agent, "a")
        cid = (await agent.client.post("/v1/conversations", headers=a)).json()["conversation_id"]
        first = await ask(agent, "one", a, cid)
        await ask(agent, "two", a, cid)
        await rate(agent, first, a)
        item = (await agent.client.get("/v1/feedback", headers=agent.auth)).json()["items"][0]
    assert item["history"] == []


@pytest.mark.parametrize("template_name", ["io"])
async def test_key_holder_lists_items_with_run_and_no_history(make_native_agent):
    async with make_native_agent(replies=["r1"]) as agent:
        a = user(agent, "a")
        run_id = await ask(agent, "one", a)
        await rate(agent, run_id, a, correction="Wrong.")
        r = await agent.client.get("/v1/feedback", headers=agent.auth)
    item = r.json()["items"][0]
    assert r.json()["next"] is None
    assert item["runId"] == run_id and item["userId"] == "a" and item["correction"] == "Wrong."
    assert item["run"]["input"] == "one" and item["run"]["output"] == "r1"
    assert item["run"]["conversationId"] is None
    assert item["history"] == []


@both
async def test_the_key_holder_routes_refuse_a_user_header(make_native_agent):
    async with make_native_agent(replies=["x"]) as agent:
        a = user(agent, "a")
        run_id = await ask(agent, "hi", a)
        fid = (await rate(agent, run_id, a)).json()["id"]
        listed = await agent.client.get("/v1/feedback", headers=a)
        put = await agent.client.put(
            f"/v1/feedback/{fid}/status", json={"status": "dismissed"}, headers=a
        )
        unauth = await agent.client.get("/v1/feedback")
    assert listed.status_code == 403 and listed.json()["detail"] == KEY_ONLY
    assert put.status_code == 403 and put.json()["detail"] == KEY_ONLY
    assert unauth.status_code == 401


@both
async def test_the_cursor_pages(make_native_agent):
    async with make_native_agent(replies=["x"] * 3) as agent:
        ids = []
        for name in ("a", "b", "c"):
            h = user(agent, name)
            ids.append((await rate(agent, await ask(agent, "hi", h), h)).json()["id"])
        first = (await agent.client.get("/v1/feedback?limit=2", headers=agent.auth)).json()
        second = (
            await agent.client.get(
                f"/v1/feedback?limit=2&since={first['next']}", headers=agent.auth
            )
        ).json()
        bad = await agent.client.get("/v1/feedback?since=junk", headers=agent.auth)
        big = await agent.client.get("/v1/feedback?limit=101", headers=agent.auth)
    assert [i["id"] for i in first["items"]] == ids[:2] and first["next"]
    assert [i["id"] for i in second["items"]] == ids[2:] and second["next"] is None
    assert bad.status_code == 400 and big.status_code == 422


@both
async def test_a_status_put_shows_in_the_callers_get(make_native_agent):
    async with make_native_agent(replies=["x"]) as agent:
        a = user(agent, "a")
        run_id = await ask(agent, "hi", a)
        fid = (await rate(agent, run_id, a)).json()["id"]
        put = await agent.client.put(
            f"/v1/feedback/{fid}/status",
            json={"status": "case_waiting", "note": "Waiting."},
            headers=agent.auth,
        )
        got = (await agent.client.get(f"/v1/runs/{run_id}/feedback", headers=a)).json()
        bad = await agent.client.put(
            f"/v1/feedback/{fid}/status", json={"status": "bogus"}, headers=agent.auth
        )
        missing = await agent.client.put(
            "/v1/feedback/fbk_nope/status", json={"status": "live"}, headers=agent.auth
        )
    assert put.status_code == 204
    assert got["status"] == "case_waiting" and got["statusNote"] == "Waiting."
    assert bad.status_code == 422 and missing.status_code == 404


@both
async def test_all_nine_statuses_are_accepted(make_native_agent):
    statuses = [
        "received", "case_waiting", "case_added", "preference", "duplicate", "dismissed",
        "proposed", "live", "reverted",
    ]  # fmt: skip
    async with make_native_agent(replies=["x"]) as agent:
        run_id = await ask(agent, "hi", agent.auth)
        fid = (await rate(agent, run_id, agent.auth)).json()["id"]
        codes = [
            (
                await agent.client.put(
                    f"/v1/feedback/{fid}/status", json={"status": s}, headers=agent.auth
                )
            ).status_code
            for s in statuses
        ]
    assert codes == [204] * 9


@both
async def test_feedback_is_kept_per_scope(make_native_agent):
    async with make_native_agent(replies=["x"]) as one, make_native_agent() as two:
        run_id = await ask(one, "hi", one.auth)
        fid = (await rate(one, run_id, one.auth)).json()["id"]
        listed = (await two.client.get("/v1/feedback", headers=two.auth)).json()["items"]
        put = await two.client.put(
            f"/v1/feedback/{fid}/status", json={"status": "live"}, headers=two.auth
        )
        foreign = await rate(two, run_id, two.auth)
    assert listed == []
    assert put.status_code == 404 and foreign.status_code == 404


@both
async def test_deleting_a_user_removes_their_feedback(make_native_agent):
    async with make_native_agent(replies=["x", "y"]) as agent:
        a, b = user(agent, "a"), user(agent, "b")
        await rate(agent, await ask(agent, "hi", a), a)
        await rate(agent, await ask(agent, "hi", b), b)
        gone = await agent.client.delete("/v1/users/a", headers=agent.auth)
        items = (await agent.client.get("/v1/feedback", headers=agent.auth)).json()["items"]
    assert gone.status_code == 204
    assert [i["userId"] for i in items] == ["b"]


async def test_memory_post_adds_a_fact(make_native_agent):
    async with make_native_agent(memory=MEMORY) as agent:
        r = await agent.client.post(
            "/v1/users/a/memory", json={"text": "Prefers metric units."}, headers=agent.auth
        )
        listed = (await agent.client.get("/v1/users/a/memory", headers=agent.auth)).json()
        secret = await agent.client.post(
            "/v1/users/a/memory", json={"text": "card 4111 1111 1111 1111"}, headers=agent.auth
        )
        bad = await agent.client.post(
            "/v1/users/%01/memory", json={"text": "x"}, headers=agent.auth
        )
    assert r.status_code == 201 and set(r.json()) == {"id"}
    assert [m["text"] for m in listed["memories"]] == ["Prefers metric units."]
    assert listed["memories"][0]["id"] == r.json()["id"]
    assert secret.status_code == 409
    assert secret.json()["detail"] == (
        "Not saved: that looks like a number or secret this agent never stores."
    )
    assert bad.status_code == 400


async def test_memory_post_is_refused_without_memory(make_native_agent):
    async with make_native_agent(prd={"memory": None}) as agent:
        r = await agent.client.post(
            "/v1/users/a/memory", json={"text": "Likes tea."}, headers=agent.auth
        )
    assert r.status_code == 409 and r.json()["detail"] == "This agent doesn't remember its users."


@both
@pytest.mark.parametrize("path", ["/v1/runs/run_x/feedback", "/v1/feedback"])
async def test_feedback_needs_the_key(make_native_agent, path):
    async with make_native_agent() as agent:
        r = await agent.client.get(path)
    assert r.status_code == 401


@both
async def test_two_first_ratings_without_a_user_make_one_row(make_native_agent):
    async with make_native_agent(replies=["x"]) as agent:
        run_id = await ask(agent, "hi", agent.auth)
        a, b = await asyncio.gather(
            rate(agent, run_id, agent.auth, rating="up"),
            rate(agent, run_id, agent.auth, rating="down"),
        )
        got = await agent.client.get(f"/v1/runs/{run_id}/feedback", headers=agent.auth)
        items = (await agent.client.get("/v1/feedback", headers=agent.auth)).json()["items"]
    assert a.status_code == 200 and b.status_code == 200
    assert a.json()["id"] == b.json()["id"] == got.json()["id"]
    assert len(items) == 1
