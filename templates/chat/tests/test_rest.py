import yaml


async def test_health_needs_no_key(make_agent):
    async with make_agent() as agent:
        r = await agent.client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_everything_else_needs_the_key(make_agent):
    async with make_agent() as agent:
        runs = await agent.client.post("/v1/runs", json={"input": "hi"})
        conv = await agent.client.post("/v1/conversations")
        msg = await agent.client.post("/v1/conversations/conv_x/messages", json={"message": "hi"})
    assert [runs.status_code, conv.status_code, msg.status_code] == [401, 401, 401]
    assert agent.model.requests == []


async def test_post_run_succeeds(make_agent):
    async with make_agent(replies=["What's your order number?"]) as agent:
        r = await agent.client.post(
            "/v1/runs", json={"input": "I want a refund"}, headers=agent.auth
        )
        run = (await agent.client.get(f"/v1/runs/{r.json()['run_id']}", headers=agent.auth)).json()
    assert r.status_code == 200
    assert r.json()["status"] == "succeeded"
    assert r.json()["output"] == "What's your order number?"
    assert run["conversation_id"] is None
    assert agent.model.requests[0]["body"]["messages"] == [
        {"role": "user", "content": "I want a refund"}
    ]


async def test_conversation_sends_prior_messages(make_agent):
    async with make_agent(replies=["What's your order number?", "Thanks, checking 123."]) as agent:
        conv = await agent.client.post("/v1/conversations", headers=agent.auth)
        cid = conv.json()["conversation_id"]
        first = await agent.client.post(
            f"/v1/conversations/{cid}/messages",
            json={"message": "Refund please"},
            headers=agent.auth,
        )
        second = await agent.client.post(
            f"/v1/conversations/{cid}/messages",
            json={"message": "It's 123"},
            headers=agent.auth,
        )
        runs = (await agent.client.get("/v1/runs", headers=agent.auth)).json()["runs"]
    assert conv.status_code == 201
    assert cid.startswith("conv_")
    assert first.json()["output"] == "What's your order number?"
    assert first.json()["conversation_id"] == cid
    assert second.json()["output"] == "Thanks, checking 123."
    assert agent.model.requests[1]["body"]["messages"] == [
        {"role": "user", "content": "Refund please"},
        {"role": "assistant", "content": "What's your order number?"},
        {"role": "user", "content": "It's 123"},
    ]
    assert [r["conversation_id"] for r in runs] == [cid, cid]


async def test_failed_turns_are_left_out_of_the_history(make_agent):
    async with make_agent(replies=[(500, "upstream down"), "Hi there"]) as agent:
        cid = (await agent.client.post("/v1/conversations", headers=agent.auth)).json()[
            "conversation_id"
        ]
        bad = await agent.client.post(
            f"/v1/conversations/{cid}/messages", json={"message": "one"}, headers=agent.auth
        )
        await agent.client.post(
            f"/v1/conversations/{cid}/messages", json={"message": "two"}, headers=agent.auth
        )
    assert bad.json()["status"] == "failed"
    assert agent.model.requests[1]["body"]["messages"] == [{"role": "user", "content": "two"}]


async def test_unknown_conversation_is_404(make_agent):
    async with make_agent() as agent:
        r = await agent.client.post(
            "/v1/conversations/conv_nope/messages", json={"message": "hi"}, headers=agent.auth
        )
        via_runs = await agent.client.post(
            "/v1/runs", json={"input": "hi", "conversation_id": "conv_nope"}, headers=agent.auth
        )
    assert r.status_code == 404
    assert via_runs.status_code == 404
    assert agent.model.requests == []


async def test_history_paginates_newest_first(make_agent):
    async with make_agent() as agent:
        ids = []
        for i in range(3):
            r = await agent.client.post("/v1/runs", json={"input": f"n{i}"}, headers=agent.auth)
            ids.append(r.json()["run_id"])
        page1 = (await agent.client.get("/v1/runs?limit=2", headers=agent.auth)).json()
        page2 = (
            await agent.client.get(
                f"/v1/runs?limit=2&cursor={page1['next_cursor']}", headers=agent.auth
            )
        ).json()
    assert [r["id"] for r in page1["runs"]] == [ids[2], ids[1]]
    assert [r["id"] for r in page2["runs"]] == [ids[0]]
    assert page2["next_cursor"] is None


async def test_package_files(make_agent):
    async with make_agent() as agent:
        pkg = agent.package
    spec = yaml.safe_load((pkg / "agent.yaml").read_text())
    assert spec["template"] == "chat@1.0"
    assert spec["model"] == "anthropic/claude-haiku-5-5"
    assert spec["rules"] == [
        "Ask for the order number before anything else",
        "Never promise a refund",
    ]
    assert "/v1/conversations" in (pkg / "README.md").read_text()
