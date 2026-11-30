import json

import yaml

JSON_PRD = {
    "outputFormat": "json",
    "outputSchema": {
        "type": "object",
        "required": ["total"],
        "properties": {"total": {"type": "number"}},
    },
}


async def test_health_needs_no_key(make_agent):
    async with make_agent() as agent:
        r = await agent.client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_runs_need_the_key(make_agent):
    async with make_agent() as agent:
        missing = await agent.client.post("/v1/runs", json={"input": "hi"})
        wrong = await agent.client.post(
            "/v1/runs", json={"input": "hi"}, headers={"Authorization": "Bearer nope"}
        )
        listing = await agent.client.get("/v1/runs")
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert wrong.status_code == 401
    assert listing.status_code == 401
    assert agent.model.requests == []


async def test_post_run_succeeds_and_is_recorded(make_agent):
    async with make_agent(replies=["Total: 12"]) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "Receipt..."}, headers=agent.auth)
        body = r.json()
        got = await agent.client.get(f"/v1/runs/{body['run_id']}", headers=agent.auth)
    assert r.status_code == 200
    assert body["status"] == "succeeded"
    assert body["output"] == "Total: 12"
    assert body["run_id"].startswith("run_")

    sent = agent.model.requests[0]
    assert sent["body"]["model"] == "claude-haiku-5-5"
    assert sent["body"]["messages"] == [{"role": "user", "content": "Receipt..."}]
    assert "small online shop" in sent["body"]["system"]
    assert "test-model-key" in (
        sent["headers"].get("x-api-key", "") + sent["headers"].get("authorization", "")
    )

    run = got.json()
    assert run["id"] == body["run_id"]
    assert run["status"] == "succeeded"
    assert run["input"] == "Receipt..."
    assert run["output"] == "Total: 12"
    assert run["model"] == "anthropic/claude-haiku-5-5"
    assert run["input_tokens"] == 11 and run["output_tokens"] == 7
    assert run["latency_ms"] >= 0
    assert run["error"] is None
    assert run["conversation_id"] is None
    assert run["created_at"]


async def test_unknown_run_is_404(make_agent):
    async with make_agent() as agent:
        r = await agent.client.get("/v1/runs/run_nope", headers=agent.auth)
    assert r.status_code == 404


async def test_input_must_be_a_non_empty_string(make_agent):
    async with make_agent() as agent:
        empty = await agent.client.post("/v1/runs", json={"input": ""}, headers=agent.auth)
        wrong = await agent.client.post("/v1/runs", json={"input": 3}, headers=agent.auth)
    assert empty.status_code == 422
    assert wrong.status_code == 422
    assert agent.model.requests == []


async def test_history_paginates_newest_first(make_agent):
    async with make_agent() as agent:
        ids = []
        for i in range(5):
            r = await agent.client.post("/v1/runs", json={"input": f"n{i}"}, headers=agent.auth)
            ids.append(r.json()["run_id"])
        page1 = (await agent.client.get("/v1/runs?limit=2", headers=agent.auth)).json()
        page2 = (
            await agent.client.get(
                f"/v1/runs?limit=2&cursor={page1['next_cursor']}", headers=agent.auth
            )
        ).json()
        page3 = (
            await agent.client.get(
                f"/v1/runs?limit=2&cursor={page2['next_cursor']}", headers=agent.auth
            )
        ).json()
        bad = await agent.client.get("/v1/runs?cursor=zzz", headers=agent.auth)
        too_many = await agent.client.get("/v1/runs?limit=1000", headers=agent.auth)
    newest_first = list(reversed(ids))
    assert [r["id"] for r in page1["runs"]] == newest_first[0:2]
    assert [r["id"] for r in page2["runs"]] == newest_first[2:4]
    assert [r["id"] for r in page3["runs"]] == newest_first[4:5]
    assert page3["next_cursor"] is None
    assert page1["runs"][0]["input"] == "n4"
    assert bad.status_code == 400
    assert too_many.status_code == 422


async def test_model_error_is_a_failed_run(make_agent):
    async with make_agent(replies=[(429, "Daily spend cap reached")]) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "hi"}, headers=agent.auth)
        listed = (await agent.client.get("/v1/runs", headers=agent.auth)).json()
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "failed"
    assert body["output"] is None
    assert "429" in body["error"] and "Daily spend cap reached" in body["error"]
    assert listed["runs"][0]["status"] == "failed"


async def test_json_output_parses(make_agent):
    async with make_agent(replies=['```json\n{"total": 12.5}\n```'], prd=JSON_PRD) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "Receipt"}, headers=agent.auth)
    body = r.json()
    assert body["status"] == "succeeded"
    assert json.loads(body["output"]) == {"total": 12.5}
    system = agent.model.requests[0]["body"]["system"]
    assert "JSON" in system and '"total"' in system


async def test_invalid_json_output_is_a_failed_run(make_agent):
    async with make_agent(replies=["Sure! The total is 12."], prd=JSON_PRD) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "Receipt"}, headers=agent.auth)
        run = (await agent.client.get(f"/v1/runs/{r.json()['run_id']}", headers=agent.auth)).json()
    assert r.status_code == 200
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "The reply wasn't valid JSON"
    assert run["status"] == "failed"
    assert run["output"] == "Sure! The total is 12."


async def test_json_not_matching_the_schema_is_a_failed_run(make_agent):
    async with make_agent(replies=['{"total": "twelve"}'], prd=JSON_PRD) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "Receipt"}, headers=agent.auth)
    assert r.json()["status"] == "failed"
    assert r.json()["error"].startswith("The reply didn't match the output schema")


async def test_package_files(make_agent):
    async with make_agent(prd=JSON_PRD) as agent:
        pkg = agent.package
    for path in [
        "agent.yaml",
        "prompt.md",
        "tests/cases.yaml",
        "app/main.py",
        "Dockerfile",
        ".env.example",
        "README.md",
        "pyproject.toml",
    ]:
        assert (pkg / path).is_file(), path
    spec = yaml.safe_load((pkg / "agent.yaml").read_text())
    assert spec["name"] == "Refund helper"
    assert spec["template"] == "io@1.0"
    assert spec["model"] == "anthropic/claude-haiku-5-5"
    assert spec["output"]["format"] == "json"
    assert spec["output"]["schema"]["required"] == ["total"]
    env = (pkg / ".env.example").read_text()
    for name in ["MODEL=", "MODEL_API_KEY=", "MODEL_BASE_URL=", "AGENT_API_KEY=", "DATABASE_URL="]:
        assert name in env
    readme = (pkg / "README.md").read_text()
    assert "Refund helper" in readme and "/v1/runs" in readme
