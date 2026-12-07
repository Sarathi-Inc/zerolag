import pytest

BAD = "X-User-Id must be 1–200 printable characters."


def user(agent, name):
    return {**agent.auth, "X-User-Id": name}


@pytest.mark.parametrize("value", ["", "x" * 201, "a\x01b"])
async def test_invalid_user_header_is_400(make_agent, value):
    async with make_agent() as agent:
        r = await agent.client.get("/v1/runs", headers={**agent.auth, "X-User-Id": value})
        health = await agent.client.get("/health", headers={"X-User-Id": value})
    assert r.status_code == 400
    assert r.json() == {"detail": BAD}
    assert health.status_code == 200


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
    assert [r["id"] for r in mine] == [run_id]
    assert theirs == [] and anon == []
    assert as_b.status_code == 404


async def test_delete_user_removes_only_theirs(make_agent):
    async with make_agent(replies=["1", "2"]) as agent:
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
